import hashlib
import json
from unittest.mock import patch
from second_brain.core import storage
from second_brain.vault import api as history_archive
from second_brain.okr import okr, okr_links, okr_progress
from second_brain.planning import api as cycles
from second_brain.planning import api as plan_readiness
from second_brain.planning import api as planning
from second_brain.projects import api as direction_analytics
from second_brain.projects import api as project_updates
from second_brain.people.api import People
from second_brain.reports import weekly_evidence

if __package__:
    from .stage3_analytics_fixture import Stage3AnalyticsFixture
else:
    from stage3_analytics_fixture import Stage3AnalyticsFixture


class PeriodAnalyticsTests(Stage3AnalyticsFixture):
    def test_weekly_evidence_and_period_events_digest(self):
        # Create notes for all 3 directions
        it_note = storage.create(
            self.root, "note", "ИТ протокол",
            "2026-10-08 — выкатили новый балансировщик в прод.\n"
            "2026-10-09 — закрыли аудит сетевой политики.\n"
            "2026-10-10 — пост-закрытие: уточнили лимит памяти.\n",
            direction=self.dir_it,
        )
        perf_note = storage.create(
            self.root, "note", "Парфюм протокол",
            "2026-09-10 — старое событие августа-сентября.\n"
            "2026-10-07 — утвердили формулу ветивера.\n"
            "2026-10-09 — ждём доставку флаконов.\n",
            direction=self.dir_perfume,
        )
        pers_note = storage.create(
            self.root, "note", "Личная запись",
            "2026-10-09 — прошёл плановый осмотр.\n",
            direction=self.dir_personal,
        )

        # Create IT project + plan covering IT and perfumery (NOT personal)
        it_proj_path = storage.create(self.root, "project", "Инфраструктура Q4", direction=self.dir_it)
        it_proj_id = storage.read_record(it_proj_path)["id"]

        plan_svc = planning.Planning(self.root)
        t_it = plan_svc.create_task("Проверить балансировщик", direction=self.dir_it, project=it_proj_id, due="2026-10-12")
        t_perf = plan_svc.create_task("Закупить флаконы", direction=self.dir_perfume, due="2026-10-14")
        plan = plan_svc.create_plan("Октябрь W41")
        plan_svc.add_task(plan["id"], t_it["id"])
        plan_svc.add_task(plan["id"], t_perf["id"])

        # Add pre-closure events to IT direction, IT project, Perfumery direction, and Personal direction
        rev = project_updates.read_updates(self.root, self.dir_it)["revision"]
        project_updates.write_update(
            self.root, self.dir_it, field="event", text="Выкатили новый балансировщик в прод.",
            date="2026-10-08", sources=[self._source(it_note, "2026-10-08 — выкатили новый балансировщик в прод.")],
            revision=rev,
        )
        rev_p = project_updates.read_updates(self.root, it_proj_id)["revision"]
        project_updates.write_update(
            self.root, it_proj_id, field="event", text="Закрыли аудит сетевой политики.",
            date="2026-10-09", sources=[self._source(it_note, "2026-10-09 — закрыли аудит сетевой политики.")],
            revision=rev_p,
        )
        rev_perf = project_updates.read_updates(self.root, self.dir_perfume)["revision"]
        rev_perf = project_updates.write_update(
            self.root, self.dir_perfume, field="event", text="Утвердили формулу ветивера.",
            date="2026-10-07", sources=[self._source(perf_note, "2026-10-07 — утвердили формулу ветивера.")],
            revision=rev_perf,
        )["revision"]
        project_updates.write_update(
            self.root, self.dir_perfume, field="desk", text="Дождаться доставку флаконов.",
            date="2026-10-09", sources=[self._source(perf_note, "2026-10-09 — ждём доставку флаконов.")],
            revision=rev_perf,
        )
        rev_pers = project_updates.read_updates(self.root, self.dir_personal)["revision"]
        project_updates.write_update(
            self.root, self.dir_personal, field="event", text="Прошёл плановый осмотр.",
            date="2026-10-09", sources=[self._source(pers_note, "2026-10-09 — прошёл плановый осмотр.")],
            revision=rev_pers,
        )

        # Close the plan
        cycle_svc = cycles.Cycles(self.root)
        prev = cycle_svc.preview(plan["id"])
        cycle_svc.close(plan["id"], prev["revision"])

        # Add a POST-CLOSURE event on IT direction with an in-period date (2026-10-10)
        rev_after = project_updates.read_updates(self.root, self.dir_it)["revision"]
        project_updates.write_update(
            self.root, self.dir_it, field="event", text="Уточнили лимит памяти после закрытия.",
            date="2026-10-10", sources=[self._source(it_note, "2026-10-10 — пост-закрытие: уточнили лимит памяти.")],
            revision=rev_after,
        )

        # Closed-cycle weekly evidence must include pre-closure IT dir, IT proj, and Perfumery dir events,
        # EXCLUDE post-closure IT dir event, and EXCLUDE Personal direction (not in closed plan)!
        ev_bundle = weekly_evidence.build_weekly_evidence(
            self.root, plan["id"], start="2026-10-06", end="2026-10-12",
        )
        event_texts = [f["text"] for f in ev_bundle["facts"] if f["kind"] == "event"]
        self.assertIn("Выкатили новый балансировщик в прод.", event_texts)
        self.assertIn("Закрыли аудит сетевой политики.", event_texts)
        self.assertIn("Утвердили формулу ветивера.", event_texts)
        self.assertNotIn("Уточнили лимит памяти после закрытия.", event_texts)
        self.assertNotIn("Прошёл плановый осмотр.", event_texts)
        self.assertEqual(ev_bundle["warnings"], [])

        # Rendering weekly review via MCP report_read(action="weekly_review") succeeds cleanly
        review = self._mcp(
            "report_read",
            {"action": "weekly_review", "plan_id": plan["id"], "start": "2026-10-06", "end": "2026-10-12", "limit": 20},
        )
        rendered_texts = [item["text"] for item in review["items"]]
        self.assertTrue(any("Выкатили новый балансировщик в прод." in t for t in rendered_texts))
        self.assertTrue(any("Утвердили формулу ветивера." in t for t in rendered_texts))

        # Open-period digest via MCP report_read(action="period_events") sees ALL 3 directions + post-closure + desk
        digest = self._mcp(
            "report_read",
            {
                "action": "period_events",
                "start": "2026-10-06",
                "end": "2026-10-12",
                "include_desk": True,
                "limit": 20,
            },
        )
        self.assertEqual(digest["summary"]["totalEvents"], 5)
        self.assertEqual(digest["summary"]["directionEvents"], 4)
        self.assertEqual(digest["summary"]["projectEvents"], 1)
        self.assertEqual(digest["summary"]["openDeskCount"], 1)
        self.assertEqual(len(digest["groups"]), 3)
        perf_group = next(g for g in digest["groups"] if g["directionId"] == self.dir_perfume)
        self.assertEqual(len(perf_group["desk"]), 1)
        self.assertEqual(perf_group["desk"][0]["text"], "Дождаться доставку флаконов.")

        # Filtered by direction and include_directions=False
        only_it_proj = direction_analytics.period_events(
            self.root, start="2026-10-06", end="2026-10-12",
            direction=self.dir_it, include_directions=False, include_projects=True,
        )
        self.assertEqual(only_it_proj["summary"]["totalEvents"], 1)
        self.assertEqual(only_it_proj["items"][0]["recordType"], "project")

    def test_plan_readiness_later_direction_event_signal(self):
        note = storage.create(
            self.root, "note", "Заметки готовности",
            "2026-10-05 — стартовая оценка 30%.\n"
            "2026-10-10 — закрыли критический инцидент в ИТ.\n"
            "2026-10-12 — получили концентрат бергамота.\n",
            direction=self.dir_it,
        )
        proj_path = storage.create(self.root, "project", "Проект с задачами", direction=self.dir_it)
        proj_id = storage.read_record(proj_path)["id"]

        plan_svc = planning.Planning(self.root)
        prog_svc = okr_progress.Progress(self.root)
        t_direct = plan_svc.create_task("Прямая задача ИТ", direction=self.dir_it, due="2026-10-25")
        t_proj = plan_svc.create_task("Проектная задача ИТ", direction=self.dir_it, project=proj_id, due="2026-10-25")
        t_done = plan_svc.create_task("Завершённая прямая задача", direction=self.dir_it, due="2026-10-25")
        t_unrated = plan_svc.create_task("Неоценённая задача парфюмерии", direction=self.dir_perfume, due="2026-10-25")

        # Record readiness 30% on 2026-10-05 for t_direct and t_proj; mark t_done completed
        src_init = self._source(note, "2026-10-05 — стартовая оценка 30%.")
        for t in (t_direct, t_proj):
            r = prog_svc.readiness(t["id"])
            prog_svc.set_readiness(
                t["id"], value=30, date="2026-10-05", kind="fact",
                revision=r["revision"], actor="ai", source=src_init,
            )
        self._complete_task(t_done["id"], "2026-10-06", "Завершено владельцем")

        plan = plan_svc.create_plan("План готовности")
        for t in (t_direct, t_proj, t_done, t_unrated):
            plan_svc.add_task(plan["id"], t["id"])

        # Add fresh sourced events to IT (2026-10-10) and Perfumery (2026-10-12) directions
        rev_it = project_updates.read_updates(self.root, self.dir_it)["revision"]
        project_updates.write_update(
            self.root, self.dir_it, field="event", text="Закрыли критический инцидент в ИТ.",
            date="2026-10-10", sources=[self._source(note, "2026-10-10 — закрыли критический инцидент в ИТ.")],
            revision=rev_it,
        )
        rev_perf = project_updates.read_updates(self.root, self.dir_perfume)["revision"]
        project_updates.write_update(
            self.root, self.dir_perfume, field="event", text="Получили концентрат бергамота.",
            date="2026-10-12", sources=[self._source(note, "2026-10-12 — получили концентрат бергамота.")],
            revision=rev_perf,
        )

        # A later edit to either planned date must leave the unrated task's direction event visible.
        schedule = planning.Schedule(self.root)
        with patch("second_brain.planning.schedule.datetime") as clock:
            clock.now.return_value.isoformat.return_value = "2026-10-14T12:00:00+00:00"
            for field, day in (("start", "2026-10-16"), ("baseline", "2026-10-24")):
                preview = schedule.preview(t_unrated["id"], field, day, actor="manual")
                saved = schedule.apply(t_unrated["id"], field, day, preview["revision"], actor="manual")
                self.assertTrue(saved["changed"])

        # Verify task read count stays == 1 (no N+1 regression!)
        calls = []
        orig_read_entries = planning.Planning.read_entries

        def spy_read_entries(self_plan, kind, wanted=None, *, on_error=None):
            calls.append(kind)
            return orig_read_entries(self_plan, kind, wanted, on_error=on_error)

        with patch.object(planning.Planning, "read_entries", spy_read_entries):
            result = plan_readiness.plan_readiness(self.root, plan["id"], review_on="2026-10-15", candidates=True)
        self.assertEqual(calls.count("task"), 1)

        by_id = {row["id"]: row for row in result["items"]}
        # t_direct -> flagged with laterDirectionEvent and full coordinates
        self.assertIn("laterDirectionEvent", by_id[t_direct["id"]]["reviewFlags"])
        self.assertEqual(by_id[t_direct["id"]]["directionEventDate"], "2026-10-10")
        self.assertEqual(by_id[t_direct["id"]]["directionEventPath"], self.dir_it_path.relative_to(self.root).as_posix())
        self.assertIn("Закрыли критический инцидент", by_id[t_direct["id"]]["directionEventText"])
        self.assertIsInstance(by_id[t_direct["id"]]["directionEventLine"], int)

        # t_proj -> NOT flagged (belongs to a project)
        self.assertNotIn("laterDirectionEvent", by_id.get(t_proj["id"], {}).get("reviewFlags", []))
        # t_done -> NOT flagged (already completed)
        self.assertNotIn("laterDirectionEvent", by_id.get(t_done["id"], {}).get("reviewFlags", []))
        # t_unrated -> both unknownValue and laterDirectionEvent
        self.assertIn("unknownValue", by_id[t_unrated["id"]]["reviewFlags"])
        self.assertIn("laterDirectionEvent", by_id[t_unrated["id"]]["reviewFlags"])
        self.assertEqual(by_id[t_unrated["id"]]["directionEventDate"], "2026-10-12")

        # Cutoff on review_on="2026-10-08" excludes 2026-10-10 direction event
        earlier = self._mcp(
            "plan_read",
            {"action": "task_readiness", "plan_id": plan["id"], "review_on": "2026-10-08", "candidates": True},
        )
        earlier_direct = next((r for r in earlier["items"] if r["id"] == t_direct["id"]), None)
        self.assertNotIn("laterDirectionEvent", (earlier_direct or {}).get("reviewFlags", []))

    def test_unpackaged_activity_separates_okr_packaged_vs_unpackaged(self):
        note = storage.create(
            self.root, "note", "Операционный журнал",
            "2026-10-04 — ускорили прогон тестов на 40%.\n"
            "2026-10-06 — разобрали внеплановый инцидент DNS.\n"
            "2026-10-07 — согласовали доступ подрядчику.\n"
            "2026-10-08 — пересобрали витрину каталога.\n"
            "2026-10-09 — проверили смету ремонта.\n",
            direction=self.dir_it,
        )
        src_kr = self._source(note, "2026-10-04 — ускорили прогон тестов на 40%.")
        src_unp = self._source(note, "2026-10-06 — разобрали внеплановый инцидент DNS.")
        src_desk = self._source(note, "2026-10-07 — согласовали доступ подрядчику.")
        src_proj = self._source(note, "2026-10-08 — пересобрали витрину каталога.")

        ctx_proj_path = storage.create(self.root, "project", "Автотесты (КР)", direction=self.dir_it)
        ctx_proj_id = storage.read_record(ctx_proj_path)["id"]
        side_proj_path = storage.create(self.root, "project", "Побочный проект витрины", direction=self.dir_it)
        side_proj_id = storage.read_record(side_proj_path)["id"]

        plan_svc = planning.Planning(self.root)
        kr_svc = okr.KeyResults(self.root)
        prog_svc = okr_progress.Progress(self.root)

        plan = plan_svc.create_plan("Q4 OKR")
        goal = kr_svc.create_objective("Ускорить релизы", plan_id=plan["id"], direction=self.dir_it)
        t_kr = plan_svc.create_task("Оптимизировать CI", direction=self.dir_it, project=ctx_proj_id, due="2026-10-20")
        t_unlinked = plan_svc.create_task("Починить алерты DNS", direction=self.dir_it, due="2026-10-15")
        kr = kr_svc.create(
            "Время прогона < 10 мин", objective_id=goal["id"], target=10, unit="мин", task_ids=[t_kr["id"]],
        )
        kr_shown = kr_svc.show(kr["id"])
        okr_links.set_connection(kr_svc, kr["id"], ctx_proj_id, kind="project", present=True, revision=kr_shown["revision"])

        # Cite src_kr on t_kr readiness -> makes src_kr packaged!
        t_kr_r = prog_svc.readiness(t_kr["id"])
        prog_svc.set_readiness(
            t_kr["id"], value=40, date="2026-10-04", kind="fact",
            revision=t_kr_r["revision"], actor="ai", source=src_kr,
        )
        # Complete both tasks in range
        for task in (t_kr, t_unlinked):
            self._complete_task(task["id"], "2026-10-09", "Выполнено")

        # IT direction events: 1 already cited by KR, 1 unpackaged, 1 closed desk, 1 open desk
        rev = project_updates.read_updates(self.root, self.dir_it)["revision"]
        rev = project_updates.write_update(
            self.root, self.dir_it, field="event", text="Ускорили прогон тестов на 40%.",
            date="2026-10-04", sources=[src_kr], revision=rev,
        )["revision"]
        rev = project_updates.write_update(
            self.root, self.dir_it, field="event", text="Разобрали внеплановый инцидент DNS.",
            date="2026-10-06", sources=[src_unp], revision=rev,
        )["revision"]
        desk_res = project_updates.write_update(
            self.root, self.dir_it, field="desk", text="Согласовать доступ подрядчику.",
            date="2026-10-07", sources=[src_desk], revision=rev,
        )
        closed_desk_id = desk_res["desk"][0]["entryId"]
        rev = project_updates.close_desk(
            self.root, self.dir_it, revision=desk_res["revision"],
            entry_id=closed_desk_id, actor="ai", date="2026-10-07", record_event=True,
        )["revision"]
        project_updates.write_update(
            self.root, self.dir_it, field="desk", text="Разобрать заявку на новый стенд.",
            actor="manual", revision=rev,
        )

        # Project events on ctx_proj (packaged -> excluded) and side_proj (unlinked -> included)
        rev_ctx = project_updates.read_updates(self.root, ctx_proj_id)["revision"]
        project_updates.write_update(
            self.root, ctx_proj_id, field="event", text="Внутренний шаг КР-проекта.",
            date="2026-10-08", sources=[src_proj], revision=rev_ctx,
        )
        rev_side = project_updates.read_updates(self.root, side_proj_id)["revision"]
        project_updates.write_update(
            self.root, side_proj_id, field="event", text="Пересобрали витрину каталога.",
            date="2026-10-08", sources=[src_proj], revision=rev_side,
        )

        # Query via MCP okr_read and plan_read
        out_okr = self._mcp(
            "okr_read",
            {"action": "unpackaged_activity", "start": "2026-10-01", "end": "2026-10-15", "direction": self.dir_it, "plan_id": plan["id"]},
        )
        out_plan = self._mcp(
            "plan_read",
            {"action": "unpackaged_activity", "start": "2026-10-01", "end": "2026-10-15", "direction": self.dir_it, "plan_id": plan["id"]},
        )
        self.assertEqual(out_okr["summary"], out_plan["summary"])
        self.assertEqual(out_okr["summary"]["packagedKrCount"], 1)
        self.assertEqual(out_okr["summary"]["packagedProjectCount"], 1)
        self.assertEqual(out_okr["summary"]["packagedTaskCount"], 1)
        self.assertEqual(out_okr["summary"]["directionEvents"], 2)  # DNS + closed desk; KR-cited excluded!
        self.assertEqual(out_okr["summary"]["unlinkedProjectEvents"], 1)  # side_proj only; ctx_proj excluded!
        self.assertEqual(out_okr["summary"]["unlinkedTasks"], 1)  # t_unlinked only; t_kr excluded!
        self.assertEqual(out_okr["summary"]["openDeskCount"], 1)

        texts = [item["text"] for item in out_okr["items"]]
        self.assertNotIn("Ускорили прогон тестов на 40%.", texts)
        self.assertIn("Разобрали внеплановый инцидент DNS.", texts)
        self.assertTrue(any(item.get("closedFromDesk") for item in out_okr["items"]))
        self.assertIn("Пересобрали витрину каталога.", texts)
        self.assertNotIn("Внутренний шаг КР-проекта.", texts)
        self.assertTrue(any(item["kind"] == "unlinked_task" and item["recordId"] == t_unlinked["id"] for item in out_okr["items"]))
        self.assertEqual(out_okr["openDesk"][0]["text"], "Разобрать заявку на новый стенд.")

    def test_person_review_packet_privacy_dates_projects_tasks_and_archived_direction_events(self):
        people_svc = People(self.root)
        # 3 originals with authentic SHA-256 content hashes:
        # 1) src_shared: has a quote with an explicit date AND an undated quote whose date comes from Sources/Arrivals
        # 2) src_undated: no date in quote, no arrival metadata -> undatedFacts
        # 3) src_secret: used ONLY for a personal observation (must never leak under personal=False!)
        shared_text = (
            "2026-10-05 — провела нагрузочный прогон платёжного контура.\n"
            "Ведёт архитектурный совет команды.\n"
        )
        undated_text = "Наставник для новых инженеров качества.\n"
        secret_text = "2026-10-07 — секретная личная заметка про перегорание.\n"

        src_shared_id = hashlib.sha256(shared_text.encode("utf-8")).hexdigest()
        src_undated_id = hashlib.sha256(undated_text.encode("utf-8")).hexdigest()
        src_secret_id = hashlib.sha256(secret_text.encode("utf-8")).hexdigest()
        src_shared = {"id": src_shared_id, "path": f"Sources/Originals/{src_shared_id}.md"}
        src_undated = {"id": src_undated_id, "path": f"Sources/Originals/{src_undated_id}.md"}
        src_secret = {"id": src_secret_id, "path": f"Sources/Originals/{src_secret_id}.md"}

        (self.root / src_shared["path"]).write_text(shared_text, encoding="utf-8")
        (self.root / "Sources/Arrivals").mkdir(parents=True, exist_ok=True)
        (self.root / f"Sources/Arrivals/{src_shared_id}.md").write_text(
            "---\nreceived_at: \"2026-10-06T09:30:00+00:00\"\n---\n",
            encoding="utf-8",
        )
        (self.root / src_undated["path"]).write_text(undated_text, encoding="utf-8")
        (self.root / src_secret["path"]).write_text(secret_text, encoding="utf-8")

        with storage.write_lock(self.root):
            person = people_svc.resolve({"name": "Елена Соколова", "aliases": ["Лена"], "new": True}, src_shared_id)
            people_svc.apply(person, src_shared, [
                {"kind": "fact", "direction": self.dir_it, "visibility": "shared", "line": 1,
                 "text": "Провела нагрузочный прогон платёжного контура"},
                {"kind": "role", "direction": self.dir_it, "visibility": "shared", "line": 2,
                 "text": "Ведёт архитектурный совет команды"},
            ])
            people_svc.apply(person, src_undated, [
                {"kind": "role", "direction": self.dir_it, "visibility": "shared", "line": 1,
                 "text": "Наставник для новых инженеров качества"},
            ])

        # Project with matching event & task linked to KR mentioning alias "Лена"
        proj_path = storage.create(self.root, "project", "Стабильность платежей", direction=self.dir_it)
        proj_id = storage.read_record(proj_path)["id"]
        p_rev = project_updates.read_updates(self.root, proj_id)["revision"]
        project_updates.write_update(
            self.root, proj_id, field="event", text="Зафиксирован отчёт по нагрузке (Елена Соколова).",
            date="2026-10-05",
            sources=[{"path": src_shared["path"], "line": 1, "quote": "2026-10-05 — провела нагрузочный прогон платёжного контура."}],
            revision=p_rev,
        )

        plan_svc = planning.Planning(self.root)
        kr_svc = okr.KeyResults(self.root)
        plan = plan_svc.create_plan("Q4 Команда")
        goal = kr_svc.create_objective("Надёжность", plan_id=plan["id"], direction=self.dir_it)
        task = plan_svc.create_task("Лена: внедрить нагрузочные прогоны", direction=self.dir_it, project=proj_id, due="2026-10-20")
        kr = kr_svc.create("SLA 99.95%", objective_id=goal["id"], target=99.95, unit="%", task_ids=[task["id"]])

        # Direction events:
        # - Archived event in Archive/DirectionHistory/ mentioning surname "Соколова"
        # - Live event citing src_shared (matchKind == "source_id") WITHOUT naming her
        # - Live event citing ONLY src_secret WITHOUT naming her (MUST NOT match under personal=False!)
        filler_note = storage.create(
            self.root, "note", "События направления",
            "2026-08-12 — Соколова оптимизировала стенд для тестов.\n"
            "2026-10-01 — шаг 1.\n2026-10-02 — шаг 2.\n2026-10-03 — шаг 3.\n"
            "2026-10-04 — шаг 4.\n2026-10-08 — шаг 5.\n",
            direction=self.dir_it,
        )
        d_rev = project_updates.read_updates(self.root, self.dir_it)["revision"]
        for line in filler_note.read_text(encoding="utf-8").splitlines():
            if not line.startswith("2026-"):
                continue
            d_rev = project_updates.write_update(
                self.root, self.dir_it, field="event", text=line, date=line[:10],
                sources=[self._source(filler_note, line)], revision=d_rev,
            )["revision"]
        # Rotate August event into Archive/DirectionHistory/
        rot = history_archive.rotate(self.root, self.dir_it, as_of="2026-10-15")
        history_archive.rotate(self.root, self.dir_it, as_of="2026-10-15", apply=rot["revision"])
        d_rev = project_updates.read_updates(self.root, self.dir_it)["revision"]

        d_rev = project_updates.write_update(
            self.root, self.dir_it, field="event", text="Подтверждён нагрузочный стенд платёжного контура.",
            date="2026-10-05",
            sources=[{"path": src_shared["path"], "line": 1, "quote": "2026-10-05 — провела нагрузочный прогон платёжного контура."}],
            revision=d_rev,
        )["revision"]
        project_updates.write_update(
            self.root, self.dir_it, field="event", text="Обсудили нагрузку внутри команды.",
            date="2026-10-07",
            sources=[{"path": src_secret["path"], "line": 1, "quote": "2026-10-07 — секретная личная заметка про перегорание."}],
            revision=d_rev,
        )

        # Existing history can predate a private observation. Once that fact has been
        # recorded, a new citation of the same private passage must also be refused.
        with storage.write_lock(self.root):
            people_svc.apply(person, src_secret, [
                {"kind": "observation", "direction": self.dir_it, "visibility": "personal", "line": 1,
                 "text": "Личный риск перегорания (конфиденциально)"},
            ])
        with self.assertRaisesRegex(storage.ConflictError, "Личн"):
            project_updates.write_update(
                self.root, self.dir_it, field="event", text="Новая запись по той же строке.",
                date="2026-10-07", sources=[{"path": src_secret["path"], "line": 1, "quote": secret_text.strip()}],
                revision=project_updates.read_updates(self.root, self.dir_it)["revision"],
            )

        # Default personal=False via MCP people_read(action="review_packet")
        pkt = self._mcp(
            "people_read",
            {"action": "review_packet", "id": person["id"], "start": "2026-08-01", "end": "2026-10-15"},
        )
        self.assertFalse(pkt["personalIncluded"])
        serialized = json.dumps(pkt, ensure_ascii=False)
        self.assertNotIn("перегорания", serialized)
        self.assertNotIn("Обсудили нагрузку внутри команды.", serialized)  # personal sourceId must NOT leak!

        # Dated facts: quote-dated (2026-10-05) + arrival-dated (2026-10-06), plus 1 undated fact
        by_basis = {f["dateBasis"]: f for f in pkt["facts"]}
        self.assertEqual(by_basis["quote"]["date"], "2026-10-05")
        self.assertEqual(by_basis["arrival"]["date"], "2026-10-06")
        self.assertEqual(len(pkt["undatedFacts"]), 1)
        self.assertIn("Наставник", pkt["undatedFacts"][0]["text"])

        # Matched project & task with KR link
        self.assertEqual([p["id"] for p in pkt["projects"]], [proj_id])
        self.assertEqual([t["id"] for t in pkt["tasks"]], [task["id"]])
        self.assertEqual(pkt["tasks"][0]["keyResults"][0]["id"], kr["id"])

        # Direction events: both live source_id match AND archived mention match!
        match_kinds = {(e["matchKind"], e["date"]) for e in pkt["directionEvents"]}
        self.assertIn(("source_id", "2026-10-05"), match_kinds)
        self.assertIn(("mention", "2026-08-12"), match_kinds)
        archived_hit = next(e for e in pkt["directionEvents"] if e["date"] == "2026-08-12")
        self.assertIn("Archive/DirectionHistory/", archived_hit["path"])

        # Explicit personal=True includes the personal observation
        pkt_priv = self._mcp(
            "people_read",
            {"action": "review_packet", "id": person["id"], "start": "2026-08-01", "end": "2026-10-15", "personal": True},
        )
        self.assertTrue(pkt_priv["personalIncluded"])
        self.assertTrue(any(f["visibility"] == "personal" for f in pkt_priv["facts"]))

    def test_directory_only_followup_does_not_read_work_then_plan_is_available(self):
        target, other = [
            self._mcp("people_manage", {"action": "create", "name": name, "role": role})["id"]
            for name, role in (("Илья Миронов", "Инженер"), ("Павел Миронов", "Редактор"))
        ]
        plans = planning.Planning(self.root)
        plan = plans.create_plan("Проба")
        task = plans.create_task("Павел Миронов — описание", direction=self.dir_perfume)
        plans.add_task(plan["id"], task["id"])
        with patch("second_brain.planning.api.Planning.entries", side_effect=AssertionError("outside directory")):
            listed = self._mcp("people_read", {"action": "list", "match": "Миронов"})
            self.assertEqual({row["id"] for row in listed["items"]}, {target, other})
            card = self._mcp("people_read", {"action": "show", "id": target})
            self.assertEqual((card["role"], card["availability"]), ("Инженер", "notChecked"))
            self.assertFalse(card["personalIncluded"])
            self.assertNotIn(task["id"], json.dumps(card))
        view = self._mcp("plan_read", {"action": "view", "plan_id": plan["id"]})
        self.assertIn(task["id"], json.dumps(view))
        for compact in (True, False):
            pkt = self._mcp("people_read", {"action": "review_packet", "id": target, "compact": compact})
            self.assertEqual(pkt["tasks"][0]["matchKind"], "mention")
            self.assertEqual(pkt["coverage"]["assignment"], "notChecked")
            self.assertEqual(pkt["coverage"]["availability"], "notChecked")
            self.assertEqual(pkt["coverage"]["undatedTasks"], 1)
            self.assertEqual(pkt["summary"]["projectsTotal"], 0)

    def test_review_aligned_offsets_keep_ids_limits_and_unknown_availability(self):
        person = self._mcp("people_manage", {"action": "create", "name": "Марта Волина"})["id"]
        request = {"action": "review_packet", "id": person}
        empty = self._mcp("people_read", request)
        self.assertEqual(empty["summary"]["tasksTotal"], 0)
        self.assertEqual(empty["coverage"]["availability"], "notChecked")
        self.assertFalse(empty["truncated"])
        ids = set()
        for d in (self.dir_it, self.dir_personal, self.dir_perfume):
            for i in range(3):
                task = planning.Planning(self.root).create_task(f"Марта — {i} " + "Ш" * 85, direction=d)
                ids.add(task["id"])
        for compact in (True, False):
            seen = set()
            offset = 0
            while True:
                page = self._mcp("people_read", dict(request, offset=offset, limit=8, compact=compact, max_chars=2100))
                self.assertLessEqual(len(json.dumps(page, separators=(",", ":"), ensure_ascii=False).encode()), 2100)
                self.assertEqual(page["summary"]["tasksTotal"], 9)
                self.assertEqual(page["coverage"]["availability"], "notChecked")
                self.assertEqual(page["offset"], len(seen))
                self.assertTrue(page["tasks"])
                self.assertEqual(page["scope"]["tasks"], "completionOrOpen")
                seen.update(item["id"] for item in page["tasks"])
                if not page["truncated"]:
                    self.assertNotIn("nextOffset", page)
                    break
                self.assertTrue(page["budgetTruncated"])
                self.assertEqual(page["nextOffset"], len(seen))
                offset = page["nextOffset"]
            self.assertEqual(seen, ids)
        for args in ({"offset": -1}, {"offset": True}, {"max_chars": 999}, {"max_chars": 40001}):
            self.assertTrue(self.mcp.call_tool("people_read", {**request, **args})["isError"])

    def test_review_retains_conflicting_dates_and_unavailable_original_on_every_page(self):
        raw = "2026-03-03 — участие в сверке.\nОбработка заявок.\n"
        digest = hashlib.sha256(raw.encode()).hexdigest()
        src = {"id": digest, "path": f"Sources/Originals/{digest}.md"}
        (self.root / src["path"]).write_text(raw)
        service = People(self.root)
        with storage.write_lock(self.root):
            person = service.resolve({"name": "Иван Щукин", "new": True}, digest)
            service.apply(person, src, [
                {"kind": "fact", "direction": self.dir_it, "visibility": "shared", "line": 1,
                 "text": "2026-03-04 — участие в сверке."},
                {"kind": "role", "direction": self.dir_personal, "visibility": "shared", "line": 2,
                 "text": "Обработка заявок."},
            ])
        args = {"action": "review_packet", "id": person["id"], "limit": 1}
        for compact in (True, False):
            first = self._mcp("people_read", dict(args, compact=compact))
            self.assertEqual(first["coverage"]["dateConflicts"], 1)
            self.assertEqual(first["summary"]["undatedFactsTotal"], 2)
            tail = self._mcp("people_read", dict(args, compact=compact, offset=first["nextOffset"]))
            rows = first["undatedFacts"] + tail["undatedFacts"]
            self.assertEqual([x["dateCandidates"] for x in rows if x.get("dateConflict")],
                             [["2026-03-03", "2026-03-04"]])
            self.assertTrue(all(x["sourceAvailable"] and x["date"] is None for x in rows))
        (self.root / src["path"]).write_text("2025-01-01. Подмена.\n")
        stale = self._mcp("people_read", args)
        self.assertFalse(stale["undatedFacts"][0]["sourceAvailable"])
        self.assertEqual(stale["coverage"]["unavailableFacts"], 2)
        self.assertNotIn("2025-01-01", json.dumps(stale))

    def test_period_summary_keeps_scope_event_time_and_cursor_when_compact(self):
        note = storage.create(self.root, "note", "Сверка", "2026-10-10 — первый этап.\n2026-10-11 — второй этап.")
        for n in (10, 11):
            text = f"2026-10-{n}"
            project_updates.write_update(
                self.root, self.dir_it, field="event", text="Состоялась сверка", date=text,
                sources=[self._source(note, text)], revision=project_updates.read_updates(self.root, self.dir_it)["revision"],
            )
        period = dict(action="period_events", start="2026-10-01", end="2026-10-31")
        page = self._mcp("report_read", dict(period, compact=True))
        cite, = page["groups"][0]["events"][0]["sources"]
        self.assertEqual(cite["sourceId"], storage.read_record(note)["id"])
        verified = self._mcp("vault_inspect", dict(action="verify_citations", citations=[cite]))
        self.assertTrue(verified["allVerified"])
        note.unlink()
        for compact in (True, False):
            args = dict(action="period_events", start="2026-10-01", end="2026-10-31", direction=self.dir_it,
                        include_projects=False, compact=compact, limit=1)
            p = self._mcp("report_read", args)
            self.assertEqual(p["scope"]["dateBasis"], "event")
            self.assertEqual(p["summary"]["totalEvents"], 2)
            self.assertFalse(p["scope"]["projects"])
            self.assertEqual(p["nextOffset"], 1)
            ref, = p["groups"][0]["events"][0]["sources"]
            self.assertEqual(ref["sourceId" if compact else "id"], cite["sourceId"])
            self.assertFalse(ref["available"])
            self.assertFalse(self._mcp("report_read", {**args, "offset": p["nextOffset"]})["truncated"])
