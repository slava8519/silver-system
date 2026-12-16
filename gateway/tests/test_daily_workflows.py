"""Exercise all daily Inbox, People and Reports actions over a real local MCP session."""
from __future__ import annotations

import json
from zipfile import ZipFile

from second_brain.gateway import api
from second_brain_gateway.effects import ACTIONS

from daily_harness import DailyHarness


class DailyWorkflows(DailyHarness):
    def assert_actions(self, *tools: str) -> None:
        expected = {(tool, action) for tool in tools for action in ACTIONS[tool]}
        self.assertEqual(expected, {pair for pair in self.covered if pair[0] in tools})

    async def direction(self, name: str) -> str:
        item = await self.call("record_write", action="create", type="direction", title=name, request_id="area-1")
        return item["id"]

    async def test_inbox_and_people(self) -> None:
        area = await self.direction("ИТ проекты")
        rules = dict(direction=area, instructions="Вносить роли и оставлять вопросы владельцу.")
        policy = await self.call("inbox_manage", action="save_rule", **rules, revision=None,
                                 person_visibilities=["shared", "personal"])
        await self.error("inbox_manage", action="save_rule", **rules, revision=None)
        shared = "Саша ведёт запуск."
        private = "PRIVATE-OBSERVATION-1774"
        pending = "Готовность пока неизвестна."
        meeting = await self.call("inbox_manage", action="capture_text", title="Проверка запуска",
                                  text="\n".join((shared, private, pending)))
        for tool in ("inbox_read", "inbox_manage"):
            for action in ("list", "new"):
                result = await self.call(tool, action=action, limit=1)
                self.assertEqual(result["items"][0]["path"], meeting["path"])
            page = await self.call(tool, action="read", path=meeting["path"], start=1, limit=1)
            self.assertEqual(page["revision"], meeting["revision"])
            self.assertEqual(page["lines"][0]["n"], 1)
            rule = await self.call(tool, action="rules", direction=area, compact=False)
            self.assertEqual(rule["items"][0]["revision"], policy["revision"])

        process = dict(path=meeting["path"], person={"name": "Саша Орлова", "new": True},
                       facts=[dict(kind="role", visibility="shared", line=1, text=shared, direction=area),
                              dict(kind="observation", visibility="personal", line=2, text=private, direction=area)],
                       remaining="queue")
        await self.error("inbox_manage", action="process", **process, revision="0" * 64)
        receipt = await self.call("inbox_manage", action="process", **process, revision=meeting["revision"])
        self.assertTrue(receipt["remainingQueued"])
        source = receipt["source"]["id"]
        for tool in ("inbox_read", "inbox_manage"):
            original = await self.call(tool, action="original", source_id=source, remaining=True)
            self.assertEqual([line["n"] for line in original["lines"]], [3])
        await self.triage(meeting["path"], source, pending)
        await self.recover(area, policy["revision"])
        await self.windows_and_file()
        await self.people(receipt["personId"], shared, private)
        self.assert_actions("inbox_read", "inbox_manage", "people_read", "people_manage")
        status = json.dumps(api.status(self.home, self.vault), ensure_ascii=False)
        for marker in (private, "Саша Орлова", "Проверка запуска", str(self.vault)):
            self.assertNotIn(marker, status)

    async def triage(self, path: str, source: str, pending: str) -> None:
        received = await self.call("inbox_manage", action="apply", path=path, revision=source,
                                   actions=[dict(kind="triage", line=3, quote=pending, reason="Оставить как контекст?")])
        question = received["triage"][0]["id"]
        for tool in ("inbox_read", "inbox_manage"):
            page = await self.call(tool, action="triage")
            self.assertEqual(page["items"][0]["id"], question)
        decision = await self.call("inbox_manage", action="resolve", id=question, clarification="Только контекст")
        payload = dict(path=path, revision=source, triage_id=question, actions=[dict(kind="context", line=3, quote=pending)])
        await self.error("inbox_manage", action="apply", **payload, clarification_revision="1" * 64)
        done = await self.call("inbox_manage", action="apply", **payload,
                               clarification_revision=decision["clarification_revision"])
        self.assertEqual(done["context"], 1)
        self.assertEqual(done["check"]["status"], "ok")

    async def recover(self, area: str, rule: str) -> None:
        header, quote = "Синк 15 апреля 2026 г.", "Утвердили план проверки."
        captured = await self.call("inbox_manage", action="capture_text", text=header + "\n" + quote)
        initial = await self.call("project_updates", action="read", id=area)
        event = dict(kind="direction_event", direction=area, line=2, quote=quote, rule_revision=rule,
                     expected_revision=initial["revision"])
        day = "2026-04-15"
        failed = await self.call("inbox_manage", action="apply", path=captured["path"], revision=captured["revision"],
                                 actions=[dict(kind="context", line=1, quote=header), dict(event, date=day)])
        question, = failed["triage"]
        self.assertTrue(question["retryable"])
        retry = await self.call("inbox_manage", action="retry", id=question["id"], actions=[event])
        self.assertEqual(retry["actor"], "ai")
        source = retry["source"]
        stored = await self.call("project_updates", action="read", id=area)
        row, = stored["events"]
        self.assertIsNone(row["date"])
        evidence = dict(path=source["path"], line=1, quote=header)
        actions = [dict(kind="date", card_id=area, entry_id=row["entryId"], date=day, sources=[evidence],
                        reason="Дата указана в заголовке протокола.")]
        previews = []
        for tool in ("inbox_read", "inbox_manage"):
            details = await self.call(tool, action="history_sources", source_id=source["id"])
            self.assertTrue(any(i["kind"] == "direction_event" for i in details["items"]))
            preview = await self.call(tool, action="history_preview", actions=actions)
            self.assertTrue(preview["applicable"], preview)
            previews.append(preview["revision"])
        self.assertEqual(len(set(previews)), 1)
        self.assertEqual(stored, await self.call("project_updates", action="read", id=area))
        request = "recover-test"
        change = dict(action="history_apply", actions=actions, request_id=request, revision=previews[0])
        await self.error("inbox_read", **change)
        applied = await self.call("inbox_manage", **change)
        self.assertTrue(applied["changed"])
        for tool in ("inbox_read", "inbox_manage"):
            self.assertEqual(await self.call(tool, action="history_receipt", request_id=request), applied)
        fixed, = (await self.call("project_updates", action="read", id=area))["events"]
        self.assertEqual((fixed["entryId"], fixed["date"], fixed["author"]), (row["entryId"], day, "ai"))
        reversed_ = await self.call("inbox_manage", action="history_undo", request_id=request,
                                    revision=applied["revision"])
        self.assertEqual(reversed_["status"], "undone")
        self.assertEqual(stored, await self.call("project_updates", action="read", id=area))

    async def windows_and_file(self) -> None:
        for i, tool in enumerate(("inbox_read", "inbox_manage")):
            captured = await self.call("inbox_manage", action="capture_text", title=f"Окно {i}", text=f"Контекст {i}.")
            window = await self.call(tool, action="prepare_chunk", path=captured["path"])
            self.assertEqual(window["status"], "ready")
            payload = dict(chunk_id=window["chunkId"], actions=[dict(kind="context", line=1)])
            await self.error("inbox_read", action="apply_chunk", **payload)
            await self.call("inbox_manage", action="apply_chunk", **payload)
        preview = await self.call("inbox_manage", action="archive", apply=False)
        self.assertEqual(preview["archived"], 0)
        await self.call("inbox_manage", action="archive", apply=True)
        doc = self.base / "Проверка данных.docx"
        with ZipFile(doc, "w") as archive:
            archive.writestr(
                "word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>7500 RPS</w:t></w:r></w:p></w:body></w:document>',
            )
        await self.error("inbox_manage", action="capture_file", file_path=str(self.base))
        refusal = await self.error("inbox_manage", action="capture_file", file_path=str(doc))
        self.assertIn("confirmation_required", refusal)
        self.assertFalse((self.vault / "Inbox" / doc.name).exists())
        upload = await self.call("inbox_manage", action="capture_file", file_path=str(doc))
        self.assertIn("confirmation_required", await self.error(
            "inbox_manage", action="capture_file", file_path=str(doc)))
        payload = self.base / "units.json"
        payload.write_text('{"units":[{"unit_path":"Example unit"}]}')
        params = dict(action="org_sync", payload_path=str(payload), dry_run=True)
        self.assertIn("confirmation_required", await self.error("people_manage", **params))
        self.assertTrue((await self.call("people_manage", **params))["dryRun"])
        extracted = await self.call("inbox_manage", action="extract_text", path=upload["path"])
        self.assertEqual(extracted["sourceSha256"], upload["revision"])
        result = await self.call("inbox_read", action="read", path=extracted["path"], limit=60)
        self.assertIn("7500 RPS", str(result["lines"]))
        repeated = await self.call("inbox_manage", action="extract_text", path=upload["path"])
        self.assertTrue(repeated["reused"])

    async def people(self, person: str, shared: str, private: str) -> None:
        for tool in ("people_read", "people_manage"):
            card = await self.call(tool, action="show", id=person)
            self.assertNotIn(private, str(card))
            fact, = card["facts"]
            self.assertEqual(fact["text"], shared)
            original = await self.call(tool, action="evidence", id=person, fact_id=fact["id"])
            self.assertEqual(original["text"], shared)
            review = await self.call(tool, action="review_packet", id=person)
            self.assertNotIn(private, str(review))
        correction = dict(id=person, action="correct", fact_id=fact["id"], text="Саша отвечает за запуск.")
        fixed = await self.call("people_manage", **correction, revision=card["revision"])
        self.assertNotEqual(fixed["revision"], card["revision"])
        await self.error("people_manage", **correction, revision=card["revision"])
        await self.call("people_manage", action="person_update", id=person, revision=fixed["revision"], role="Координатор")
        history = await self.call("people_read", action="show", id=person, history=True)
        self.assertEqual(history["facts"][0]["text"], correction["text"])
        self.assertIn(shared, str(history["facts"][0]["history"]))
        await self.teams(person)
        sync = dict(action="org_sync", people=[dict(name="Алла Белова", external_id="synthetic-01")])
        preview = await self.call("people_manage", **sync, dry_run=True)
        await self.call("people_manage", **sync, dry_run=False, plan_hash=preview["planHash"])
        after = await self.call("people_read", action="list", match="Алла Белова")
        self.assertEqual(after["total"], 1)

    async def teams(self, person: str) -> None:
        team = await self.call("people_manage", action="create", kind="team", name="Группа", request_id="group-1")
        group = team["id"]
        joined = await self.call("people_manage", action="team_member", id=group, person=person,
                                 present=True, revision=team["revision"])
        renamed = await self.call("people_manage", action="team_rename", id=group, name="Старт", revision=joined["revision"])
        await self.call("people_manage", action="team_update", id=group, revision=renamed["revision"], summary="Запуск")
        ctx = await self.call("people_read", action="owner_context")
        choice = dict(owner=person, team=group, revision=ctx["revision"])
        await self.error("people_read", action="owner_context", **choice)
        await self.call("people_manage", action="owner_context", **choice)
        for tool in ("people_read", "people_manage"):
            owner = await self.call(tool, action="owner_context")
            self.assertEqual(owner["owner"]["id"], person)
            self.assertEqual(owner["team"]["id"], group)
            members = await self.call(tool, action="team_show", id=group)
            self.assertEqual(members["members"][0]["id"], person)
            groups = await self.call(tool, action="teams", person=person)
            self.assertEqual(groups["items"][0]["id"], group)
            people = await self.call(tool, action="list", team_id=group)
            self.assertEqual(people["items"][0]["id"], person)
            await self.call(tool, action="org_tree", include_members=True)
            await self.call(tool, action="org_chain", id=person)

    async def test_reports(self) -> None:
        area = await self.direction("Парфюмерия")
        fact = "Проба кедра готова."
        note = await self.call("record_write", action="create", type="note", direction=area,
                               title="Серия проб", body=fact, request_id="ref-1")
        excerpt = await self.call("read_lines", path=note["path"], start=1, end=20)
        line = next(int(s.split(":", 1)[0]) for s in excerpt["text"].splitlines() if fact in s)
        sources = [dict(path=note["path"], line=line, quote=fact)]
        spec = dict(title="Дневник", audience="Автор", guidance="Цитировать протокол.", body="## Проба")
        await self.error("report_read", action="templates", **spec)
        template = await self.call("report_manage", action="templates", **spec, request_id="tpl-1")
        settings = dict(title="Недельный отчёт", template_id=template["id"], cadence="weekly", start="2026-11-23")
        await self.error("report_read", action="series", **settings)
        series = await self.call("report_manage", action="series", **settings, request_id="series-1")
        draft = await self.call("report_manage", action="save", title="Проба 1", template_id=template["id"],
                                template_version=template["version"], sources=sources,
                                body="## Проба\nКедр", draft=True, request_id="issue-1")
        issue = draft["id"]
        amended = await self.call("report_manage", action="edit", id=issue, revision=draft["revision"],
                                  body="## Проба\n" + fact, sources=sources)
        await self.error("report_manage", action="finalize", id=issue, revision=draft["revision"])
        final = await self.call("report_manage", action="finalize", id=issue, revision=amended["revision"])
        self.assertEqual(final["editorialStatus"], "final")
        for tool in ("report_read", "report_manage"):
            listed = await self.call(tool, action="list")
            self.assertEqual(listed["items"][0]["id"], issue)
            content = await self.call(tool, action="show", id=issue)
            self.assertEqual(content["revision"], final["revision"])
            source = await self.call(tool, action="source", id=issue, index=0)
            self.assertTrue(source["available"])
            self.assertEqual(source["line"], line)
            await self.error(tool, action="source", id=issue, index=1)
            await self.call(tool, action="period_events", start="2026-11-23", end="2026-11-29")
            for action, expected in (("templates", template), ("series", series)):
                row = await self.call(tool, action=action, id=expected["id"])
                self.assertEqual(row["id"], expected["id"])

        # A manual edit to a cited note forces fresh review before approval.
        revision = await self.call("report_manage", action="edit", id=issue, revision=final["revision"],
                                   body="## Итоги\n" + fact, sources=sources)
        path = self.vault / note["path"]
        path.write_text(path.read_text(encoding="utf-8").replace(fact, "Отложено."), encoding="utf-8")
        finalize = dict(action="finalize", id=issue, revision=revision["revision"])
        await self.error("report_manage", **finalize)
        pending = await self.call("report_read", action="show", id=issue)
        self.assertEqual(pending["editorialStatus"], "draft")
        self.assertFalse(pending["sources"][0]["available"])
        self.assertEqual(pending["sources"][0]["quote"], fact)
        await self.call("report_manage", **finalize, reviewed_unavailable=[1])
        approved = await self.call("report_read", action="show", id=issue)
        self.assertEqual(approved["finalizedUnavailable"], "1")
        await self.weekly()
        self.assert_actions("report_read", "report_manage")

    async def weekly(self) -> None:
        plan = await self.call("plan_gantt", action="create", title="План недели", request_id="plan-1")
        preview = await self.call("plan_gantt", action="close_preview", id=plan["id"])
        await self.call("plan_gantt", action="close_apply", id=plan["id"], revision=preview["revision"])
        period = dict(action="weekly_review", plan_id=plan["id"], start="2026-11-23", end="2026-11-29", timezone="UTC")
        await self.error("report_read", **period, save=True)
        for tool in ("report_read", "report_manage"):
            review = await self.call(tool, **period, save=False)
            self.assertEqual(review["planId"], plan["id"])
        saved = await self.call("report_manage", **period, save=True)
        self.assertEqual(saved["planId"], plan["id"])
