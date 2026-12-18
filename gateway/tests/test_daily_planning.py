"""Successful real Gateway calls for every planning, task and OKR action."""

from __future__ import annotations

from daily_harness import DailyHarness, Json, Stdio
from second_brain_gateway.effects import ACTIONS


_PLANNING = {"plan_read", "plan_gantt", "task_manage", "okr_manage", "okr_read"}
_DATE = "2026-04-08"


class DailyPlanningTests(DailyHarness):
    async def test_plan_membership_checks_the_destination_revision(self) -> None:
        direction = await self.call("record_write", action="create", type="direction", title="Мастерская")
        plan = await self.call("plan_gantt", action="create", title="Открытие")
        first, second = [await self.call("task_manage", action="create", title=title, direction=direction["id"])
                         for title in ("Проверить окна", "Проверить вентиляцию")]
        request = dict(action="add_to_plan", plan_id=plan["id"], task_id=second["id"])
        for missing in ({}, {"revision": ""}, {"revision": "  "}):
            self.assertIn("gateway/revision_required", await self.error("task_manage", **request, **missing))
        before = await self.call("plan_read", action="summary", id=plan["id"])
        self.assertEqual(before["uniqueTasks"], 0)
        updated = await self.call("task_manage", **dict(request, task_id=first["id"]), revision=before["revision"])
        stale = await self.client.invoke("task_manage", dict(request, revision=before["revision"]))
        self.assertTrue(stale["isError"])
        self.assertEqual(stale["_meta"]["second-brain/error"], "conflict")
        view = await self.call("plan_read", action="view", id=plan["id"])
        self.assertEqual([row["id"] for row in view["items"]], [first["id"]])
        self.assertEqual(view["revision"], updated["revision"])

    async def test_cascade_approval_is_bound_to_child_membership_and_revisions(self) -> None:
        direction = await self.call("record_write", action="create", type="direction", title="Испытания")
        project = await self.call("record_write", action="create", type="project",
                                  title="Мятная серия", direction=direction["id"])
        first = await self.call("task_manage", action="create", title="Первый", project=project["id"])
        tool = "plan_gantt"
        request = dict(action="close_with_cascade", id=project["id"], resolution="cancelled",
                       reason="Серия снята с испытаний", date=_DATE)
        preview = await self.client.invoke(tool, dict(request, dry_run=True))
        token = preview["_meta"]["second-brain/cascade"]
        direct = Stdio()
        self.addAsyncCleanup(direct.close)
        await direct.start(self.vault, self.home)
        original = await direct.invoke(tool, dict(request, dry_run=True))
        self.assertNotIn("_meta", original)
        self.assertEqual({k: v for k, v in preview.items() if k != "_meta"}, original)
        self.assertEqual([r["id"] for r in original["structuredContent"]["tasks"]], [first["id"]])
        apply = dict(request, dry_run=False, revision=original["structuredContent"]["target"]["revision"])
        denied = await self.error(tool, **apply)
        self.assertIn(token, denied)
        self.approve(tool, apply, denied)

        # A second writer adds work without touching the parent. Check after owner approval.
        second = (await direct.invoke("task_manage", dict(action="create", title="Второй",
                                                          project=project["id"])))["structuredContent"]
        stale = await self.client.invoke(tool, apply)
        self.assertTrue(stale["isError"])
        self.assertEqual(stale["_meta"]["second-brain/error"], "conflict")
        self.assertIn("preview_required", await self.error(tool, **apply))
        for task in (first, second):
            current = await self.call("task_manage", action="show", id=task["id"])
            self.assertEqual(current["revision"], task["revision"])

        before = await self.call(tool, dry_run=True, **request)
        self.assertEqual(before["target"]["revision"], apply["revision"])
        self.assertEqual({r["id"] for r in before["tasks"]}, {first["id"], second["id"]})
        previous = self.approve(tool, apply, await self.error(tool, **apply))
        # A forecast changes the child revision but leaves the public preview identical.
        change = dict(action="schedule", id=first["id"], field="forecast", value="2026-04-09")
        forecast = await self.call("task_manage", **change)
        await self.call("task_manage", **change, revision=forecast["revision"])
        self.assertEqual(before, await self.call(tool, dry_run=True, **request))
        renewed = self.approve(tool, apply, await self.error(tool, **apply))
        self.assertNotEqual(previous, renewed)
        result = await self.call(tool, **apply)
        self.assertEqual({r["id"] for r in result["tasksUpdated"]}, {first["id"], second["id"]})

    async def test_complete_plan_cycle(self) -> None:
        direction = await self.call("record_write", action="create", type="direction", title="Парфюмерия")
        direction_id = direction["id"]
        project = await self.call("record_write", action="create", type="project",
                                  title="Мятная серия", direction=direction_id)
        evidence = await self.evidence(direction_id)
        plan = await self.call("plan_gantt", action="create", title="Неделя испытаний", request_id="week")
        plan_id = plan["id"]
        project_id = project["id"]
        first = await self.call("task_manage", action="create", title="Выдержка",
                                project=project_id, due="2026-04-06", request_id="mint")
        second = await self.call("task_manage", action="create", kind="milestone", title="Выпуск",
                                 project=project_id, due="2026-04-13", request_id="launch")
        for task in (first, second):
            plan = await self.call("task_manage", action="add_to_plan", task_id=task["id"],
                                   plan_id=plan_id, revision=plan["revision"])
            self.assertEqual(task["id"], plan["taskId"])
        await self.schedule(first["id"], second["id"], evidence)
        await self.feedback(plan_id, first["id"], evidence)
        await self.goals(direction_id, project_id, plan_id, first["id"], evidence)
        await self.tree(plan_id, first["id"], second["id"], project_id)
        await self.views(plan_id, project_id)
        await self.cascades(direction_id)
        transfer = await self.call("plan_gantt", action="create", title="Следующий месяц")
        current = await self.call("plan_read", action="summary", id=plan_id)
        move = dict(action="remove_task", plan_id=plan_id, revision=current["revision"], task_id=second["id"],
                    target_plan_id=transfer["id"], target_revision=transfer["revision"])
        preview = await self.call("plan_gantt", **move)
        self.assertFalse(preview["applied"])
        self.assertEqual(preview, await self.call("plan_gantt", dry_run=True, **move))
        saved = await self.call("plan_gantt", token=preview["token"], **move)
        self.assertTrue(saved["applied"])
        reread = await self.call("plan_read", action="view", id=transfer["id"])
        self.assertEqual(reread["revision"], saved["targetRevision"])
        self.assertEqual([r["id"] for r in reread["items"]], [second["id"]])
        close = await self.call("plan_gantt", action="close_preview", id=plan_id)
        saved = await self.call("plan_gantt", action="close_apply", id=plan_id, revision=close["revision"])
        self.assertEqual(saved["status"], "closed")
        expected = {(tool, action) for tool in _PLANNING for action in ACTIONS[tool]}
        self.assertEqual(expected - self.covered, set())
        self.assertEqual(len(expected), 88)

    async def monthly(self, plan: str, result: str, source: Json) -> None:
        target = {"id": plan, "owner_key": "result/" + result}
        before = await self.call("plan_read", action="outcomes", **target)
        saved = await self.call("plan_gantt", action="set_outcome", **target, mode="metric",
                                revision=before["revision"], reason="Проверяем стойкость в часах.")
        reread = await self.call("plan_gantt", action="outcomes", **target)
        self.assertEqual(reread["revision"], saved["revision"])
        self.assertEqual(reread["items"][0]["outcome"]["mode"], "metric")
        scope = {"id": plan, "result_id": result}
        series = await self.call("plan_read", action="metrics", **scope)
        criterion, = series["items"]
        await self.call("plan_gantt", action="set_metric", **scope, criterion_id=criterion["id"],
                        owner="objective", points=[], revision=series["revision"])
        updated = await self.call("plan_gantt", action="metrics", **scope)
        self.assertTrue(updated["items"][0]["ownerKey"].startswith("objective/"))
        draft = await self.call("plan_read", action="report", date=_DATE, **scope)
        cell = {"resultId": result, "month": "2026-04", "field": "done",
                "text": "Подтвердили стойкость 12 ч.", "sources": [source]}
        changed = await self.call("plan_gantt", action="edit_report", id=plan, date=_DATE,
                                  revision=draft["revision"], cells=[cell])
        saved = await self.call("plan_gantt", action="save_report", id=plan, date=_DATE, revision=changed["revision"])
        frozen = await self.call("plan_gantt", action="report", **scope, snapshot_id=saved["snapshotId"])
        self.assertTrue(frozen["readOnly"])
        self.assertEqual(frozen["objectives"][0]["results"][0]["cells"][0]["done"]["text"], cell["text"])

    async def evidence(self, direction: str) -> Json:
        text = "2026-04-08. Проверена стойкость 12 ч. Готовность 50%. Выдержка завершена."
        note = await self.call("record_write", action="create", type="note", direction=direction,
                               title="Протокол измерения", body=text)
        matches = await self.call("vault_search", query="стойкость", scopes=["note"])
        source = matches["items"][0]
        self.assertEqual(source["path"], note["path"])
        return {"path": note["path"], "line": source["start"], "quote": text}

    async def schedule(self, first: str, second: str, source: Json) -> None:
        listed = await self.call("task_manage", action="list", limit=1)
        self.assertEqual(listed["total"], 2)
        task = await self.call("task_manage", action="show", id=first)
        progress = await self.call("task_manage", action="readiness", id=first, date=_DATE, value=50, kind="fact",
                                   revision=task["revision"], source=source)
        self.assertEqual(progress["readiness"]["value"], "50")
        read = await self.call("plan_read", action="task_readiness", task_id=first)
        self.assertEqual(read["readiness"]["value"], "50")
        for field, value in (("due", "2026-04-07"), ("forecast", "2026-04-09")):
            data = dict(action="schedule", id=first, field=field, value=value)
            if field == "due":
                data.update(reason="Исправлена опечатка в протоколе", correction=True)
            before = await self.call("task_manage", **data)
            saved = await self.call("task_manage", **data, revision=before["revision"])
            self.assertEqual(saved[field], value)
            if field == "due":
                self.assertTrue(saved["change"]["correction"])
                self.assertEqual(saved["change"]["reason"], data["reason"])
        before_link = await self.call("task_manage", action="dependency", id=second)
        edge = dict(action="dependency", id=second, predecessor=first)
        self.assertIn("gateway/revision_required", await self.error("task_manage", **edge))
        links = await self.call("task_manage", action="dependency", id=second, predecessor=first, revision=before_link["revision"])
        self.assertEqual(links["predecessors"][0]["id"], first)
        self.assertIn("gateway/revision_required", await self.error("task_manage", **edge, remove=True))
        self.assertEqual(await self.call("task_manage", action="dependency", id=second), links)
        stale = await self.client.invoke("task_manage", dict(action="dependency", id=second, predecessor=first,
                                                            remove=True, revision=before_link["revision"]))
        self.assertEqual(stale["_meta"]["second-brain/error"], "conflict")
        scenario = dict(id=first, forecast="2026-04-10")
        preview = await self.call("plan_read", action="task_scenario", **scenario)
        readonly = await self.call("plan_read", action="task_scenario", apply=False, **scenario)
        self.assertEqual(preview, readonly)
        same = await self.call("task_manage", action="scenario", **scenario)
        self.assertEqual(preview["revision"], same["revision"])
        applied = await self.call("task_manage", action="scenario", **scenario, revision=preview["revision"])
        self.assertFalse(applied["replayed"])
        fact = dict(action="schedule", id=first, field="completed", value=_DATE, sources=[source])
        before_fact = await self.call("task_manage", **fact)
        await self.call("task_manage", **fact, revision=before_fact["revision"])
        task = await self.call("plan_read", action="task_show", task_id=first)
        for field, value in (("due", "2026-04-07"), ("forecast", "2026-04-10"), ("completed", _DATE)):
            self.assertEqual(task[field], value)
            history = await self.call("plan_read", action="task_history", task_id=first, field=field, limit=1)
            self.assertEqual(history["current"], value)
            self.assertEqual(history["items"][0]["after"], value)
            self.assertEqual(history["taskRevision"], task["revision"])
            if field == "forecast":
                previous = await self.call("plan_read", action="task_history", task_id=first,
                                           field=field, offset=history["nextOffset"])
                self.assertEqual(previous["items"][0]["after"], "2026-04-09")

    async def feedback(self, plan_id: str, first: str, source: Json) -> None:
        task = await self.call("task_manage", action="show", id=first)
        changed = await self.call("task_manage", action="gantt_edit", id=first, field="brief",
                                  text="Выдержка завершена.", sources=[source], actor="manual",
                                  revision=task["revision"])
        self.assertNotEqual(changed["revision"], task["revision"])
        self.assertTrue(changed["brief"]["manual"])
        pending = await self.call("plan_gantt", action="feedback", id=plan_id)
        row = next(item for item in pending["items"] if item["id"] == first)
        ack = await self.call("plan_gantt", action="ack_feedback", id=first, token=row["token"])
        self.assertTrue(ack["changed"])
        after = await self.call("plan_read", action="feedback", id=plan_id)
        self.assertNotIn(first, [item["id"] for item in after["items"]])

    async def goals(self, direction: str, project: str, plan: str, first: str, source: Json) -> None:
        goal = await self.call("okr_manage", action="create_objective", title="Аромат серии",
                               direction=direction, plan_id=plan)
        kr = await self.call("okr_manage", action="create_kr", title="Стойкость", direction=direction,
                             objective=goal["title"], unit="ч", target=14)
        result = kr["id"]
        kr = await self.call("okr_manage", action="assign", id=result, revision=kr["revision"], objective_id=goal["id"])
        self.assertEqual(kr["objectiveId"], goal["id"])
        kr = await self.call("okr_manage", action="context_project", id=result, revision=kr["revision"],
                             project_id=project, present=True)
        kr = await self.call("okr_manage", action="rename", id=result, revision=kr["revision"],
                             title="Стойкость на блоттере", kind="key_result")
        initiative = await self.call("okr_manage", action="create_initiative", id=result, title="Проверить шлейф",
                                     revision=kr["revision"], project_id=project, request_id="check")
        kr = await self.call("okr_manage", action="link", id=result, task_id=first, revision=initiative["resultRevision"])
        kr = await self.call("okr_manage", action="weight", id=result, task_id=first, weight=0.5, revision=kr["revision"])
        kr = await self.call("okr_manage", action="measure", id=result, value=12, date=_DATE,
                             source=source, revision=kr["revision"])
        self.assertEqual(kr["measurement"]["value"], "12")
        await self.monthly(plan, result, source)
        kr = await self.call("okr_manage", action="unlink", id=result, task_id=initiative["id"], revision=kr["revision"])
        self.assertEqual([task["id"] for task in kr["tasks"]], [first])

        metric = await self.call("okr_manage", action="create_kr", title="Замеры", objective_id=goal["id"])
        mid = metric["id"]
        metric = await self.call("okr_manage", action="criterion_add", id=mid, kind="numeric", unit="ч", operator=">=",
                                 title="Длительность", target=13, revision=metric["revision"], request_id="hours")
        cid = metric["criteria"][0]["id"]
        ids = dict(id=mid, criterion_id=cid)
        metric = await self.call("okr_manage", action="criterion_target", **ids, operator=">=", target=14,
                                 revision=metric["revision"])
        metric = await self.call("okr_manage", action="criterion_weight", **ids, weight=1,
                                 revision=metric["revision"])
        metric = await self.call("okr_manage", action="criterion_measure", **ids, date=_DATE, value=12, source=source,
                                 revision=metric["revision"])
        self.assertFalse(metric["criteriaMet"])
        metric = await self.call("okr_manage", action="criterion_resolve", **ids, date=_DATE, resolution="cancelled",
                                 reason="Сравнить в другой серии", revision=metric["revision"])
        self.assertEqual(metric["criteria"][0]["resolution"]["status"], "cancelled")
        self.assertEqual(metric["criteria"][0]["resolution"]["actor"], "ai")
        self.assertTrue(metric["criteria"][0]["resolution"]["ownerConfirmed"])
        for tool in ("okr_read", "okr_manage"):
            detail = await self.call(tool, action="criterion_show", **ids, history="measurements")
            self.assertEqual(detail["criterion"]["measurement"]["value"], "12")
            self.assertEqual((await self.call(tool, action="list", direction=direction))["total"], 2)
            self.assertEqual((await self.call(tool, action="show", id=result))["revision"], kr["revision"])
            for view in ("board", "progress", "unpackaged_activity", "work_suggestions"):
                await self.call(tool, action=view, plan_id=plan)

    async def tree(self, plan: str, first: str, second: str, project: str) -> None:
        view = await self.call("plan_gantt", action="view", id=plan)
        await self.call("plan_gantt", action="set_project", id=plan, revision=view["revision"],
                        project_id=project, present=True)
        tree = await self.call("plan_gantt", action="tree", id=plan)
        self.assertGreaterEqual(tree["total"], 2)
        revision = tree["revision"]
        for parent in (first, None):
            edit = await self.call("plan_gantt", action="set_parent", id=plan, task_id=second,
                                   parent_id=parent, revision=revision)
            self.assertEqual(edit["parentId"], parent)
            revision = edit["revision"]
        for reason in ("Вне этапа", None):
            edit = await self.call("plan_gantt", action="set_scope", id=plan, kind="task", row_id=first,
                                   reason=reason, revision=revision)
            self.assertEqual(edit["reason"], reason)
            revision = edit["revision"]

    async def views(self, plan: str, project: str) -> None:
        for tool in ("plan_read", "plan_gantt"):
            self.assertEqual((await self.call(tool, action="list"))["total"], 1)
            self.assertEqual((await self.call(tool, action="project_gantt", id=project))["scope"], "project")
            for action in ("activity", "unpackaged_activity", "work_suggestions", "offplan_gantt"):
                await self.call(tool, action=action)
            for action in ("tree", "summary", "project_history"):
                await self.call(tool, action=action, id=plan)
        page = await self.call("plan_read", action="view", id=plan, limit=1)
        ids = [row["id"] for row in page["items"]]
        expected = page["itemsTotal"]
        while "nextOffset" in page:
            page = await self.call("plan_read", action="view", id=plan, limit=1, offset=page["nextOffset"])
            ids.extend(row["id"] for row in page["items"])
        self.assertEqual(len(set(ids)), expected)
        await self.call("plan_read", action="task_list", project_id=project)
        await self.call("plan_read", action="project_updates", id=project)

    async def cascades(self, direction: str) -> None:
        args = dict(resolution="cancelled", reason="Серия снята с испытаний", date=_DATE)
        task = await self.call("task_manage", action="create", title="Просмотр", direction=direction)
        single = await self.call("task_manage", action="set_resolution", id=task["id"], revision=task["revision"], **args)
        self.assertEqual(single["resolution"], "cancelled")
        for index, tool in enumerate(("task_manage", "plan_gantt", "okr_manage")):
            task = await self.call("task_manage", action="create", title=f"Дополнительная проба {index}",
                                   direction=direction)
            request = dict(action="close_with_cascade", id=task["id"], target_kind="task", **args)
            preview = await self.call(tool, dry_run=True, **request)
            self.assertTrue(preview["dryRun"])
            self.assertEqual([row["id"] for row in preview["tasks"]], [task["id"]])
            self.assertEqual(preview["target"]["revision"], task["revision"])
            refused = await self.error(tool, dry_run=False, actor="manual", owner_confirmed=True, **request)
            self.assertIn("revision_required", refused)
            saved = await self.call(tool, dry_run=False, revision=preview["target"]["revision"], **request)
            self.assertFalse(saved["dryRun"])
