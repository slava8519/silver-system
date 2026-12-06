"""Tests for canonical Settings/State/ JSON persistence, legacy fallback, lifecycle, check, and migration."""

import json
from pathlib import Path
import tempfile
import unittest

from second_brain import (
    cycles,
    dependencies,
    gantt,
    gantt_feedback,
    gantt_groups,
    lifecycle,
    mcp_server,
    okr,
    okr_criteria,
    okr_editing,
    okr_progress,
    plan_dates,
    plan_scope,
    plan_tree,
    planning,
    project_feedback,
    project_membership,
    refresh_projects,
    schedule,
    state_migrate,
    state_store,
    storage,
    vault_check,
)


class StateStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        self.area = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        self.note_path = storage.create(self.root, "note", "Протокол", "2026-11-23 готовность 75%.", direction=self.area)
        self.note = storage.read_record(self.note_path)
        self.source = {"path": self.note_path.relative_to(self.root).as_posix(), "line": self.note["body_start"]}
        self.planning = planning.Planning(self.root)
        self.okr = okr.KeyResults(self.root)
        self.progress = okr_progress.Progress(self.root)
        self.gantt = gantt.Gantt(self.root)

    def test_five_domains_write_json_state_without_polluting_markdown(self):
        plan = self.planning.create_plan("Q4 2026")
        goal = self.okr.create_objective("Надёжность", plan_id=plan["id"], direction=self.area)
        parent = self.planning.create_task("Стенд", direction=self.area)
        child = self.planning.create_task("Нагрузка", direction=self.area)
        kr = self.okr.create("Готовность стенда", objective_id=goal["id"], task_ids=[parent["id"], child["id"]])

        plan_md_before = (self.root / plan["path"]).read_bytes()
        kr_md_before = (self.root / kr["path"]).read_bytes()
        task_md_before = (self.root / child["path"]).read_bytes()

        # 1. Plan parent hierarchy -> Settings/State/plans/<id>.json
        r_parent = plan_tree.set_parent(self.planning, plan["id"], child["id"], parent["id"], plan["revision"])
        self.assertNotEqual(r_parent["revision"], plan["revision"])
        self.assertEqual((self.root / plan["path"]).read_bytes(), plan_md_before)
        with self.assertRaises(storage.ConflictError):
            plan_tree.set_parent(self.planning, plan["id"], child["id"], None, plan["revision"])

        # 2. Plan scope exclusions -> Settings/State/plans/<id>.json
        r_scope = plan_scope.set_scope(self.root, plan["id"], "task", child["id"], "Вне расчёта", r_parent["revision"])
        self.assertNotEqual(r_scope["revision"], r_parent["revision"])
        self.assertEqual((self.root / plan["path"]).read_bytes(), plan_md_before)
        with self.assertRaises(storage.ConflictError):
            plan_scope.set_scope(self.root, plan["id"], "task", child["id"], None, r_parent["revision"])

        # 3. OKR weights -> Settings/State/key_results/<id>.json
        r_w1 = self.progress.set_weight(kr["id"], weight="0.6", revision=kr["revision"])
        r_w2 = self.progress.set_weight(kr["id"], task_id=parent["id"], weight="0.4", revision=r_w1["revision"])
        r_w3 = self.progress.set_weight(kr["id"], task_id=child["id"], weight="0.6", revision=r_w2["revision"])
        self.assertEqual((self.root / kr["path"]).read_bytes(), kr_md_before)
        with self.assertRaises(storage.ConflictError):
            self.progress.set_weight(kr["id"], weight="0.8", revision=kr["revision"])

        # 4. Task readiness -> Settings/State/tasks/<id>.json
        r_ready = self.progress.set_readiness(
            child["id"], value="75", date="2026-11-23", kind="fact", actor="ai",
            revision=child["revision"], source=self.source,
        )
        self.assertEqual((self.root / child["path"]).read_bytes(), task_md_before)
        self.assertEqual(r_ready["readiness"]["value"], "75")
        self.assertEqual(r_ready["readiness"]["line"], 0)
        with self.assertRaises(storage.ConflictError):
            self.progress.set_readiness(
                child["id"], value="80", date="2026-11-24", kind="estimate", actor="manual",
                reason="Оценка", revision=child["revision"],
            )

        # 5. Gantt audit history -> Settings/State/tasks/<id>.json (no ## История Ганта in MD)
        edited = self.gantt.edit({
            "id": child["id"], "revision": r_ready["revision"], "field": "brief",
            "actor": "manual", "text": "Идут испытания",
        })
        self.assertEqual(edited["historyTotal"], 1)
        child_md = (self.root / child["path"]).read_text()
        self.assertNotIn("## История Ганта", child_md)
        self.assertNotIn("<!-- brain-gantt-change:", child_md)
        self.assertNotIn("<!-- task-readiness:", child_md)

        # Verify Settings/State files contain expected canonical JSON domains
        plan_state = state_store.read_state(self.root, "plan", plan["id"])
        self.assertEqual(plan_state["parents"], {child["id"]: parent["id"]})
        self.assertEqual(len(plan_state["scopeHistory"]), 1)

        kr_state = state_store.read_state(self.root, "key_result", kr["id"])
        self.assertEqual(kr_state["weights"]["objective"][goal["id"]], "0.6")
        self.assertEqual(kr_state["weights"]["task"], {parent["id"]: "0.4", child["id"]: "0.6"})

        task_state = state_store.read_state(self.root, "task", child["id"])
        self.assertEqual(len(task_state["readiness"]), 1)
        self.assertEqual(len(task_state["ganttHistory"]), 1)

        # Unlinking a task removes its JSON weight cleanly
        unlinked = self.okr.unlink(kr["id"], child["id"], revision=r_w3["revision"])
        self.assertNotIn(child["id"], unlinked["taskWeights"])
        self.assertNotIn(child["id"], state_store.read_state(self.root, "key_result", kr["id"])["weights"]["task"])

        # Vault integrity check passes with zero issues
        check = vault_check.check_vault(self.root)
        self.assertEqual(check["status"], "ok")
        self.assertEqual(check["issues"]["total"], 0)

    def test_corrupt_and_orphan_state_detected_by_vault_check(self):
        plan = self.planning.create_plan("Проверка состояния")
        task = self.planning.create_task("Задача", direction=self.area)
        self.planning.add_task(plan["id"], task["id"])
        rev = self.planning.view(plan["id"])["revision"]
        plan_scope.set_scope(self.root, plan["id"], "task", task["id"], "Тест", rev)

        # Orphan state file
        state_store.write_domain(self.root, "task", "missing-task-id", "readiness", [])
        check = vault_check.check_vault(self.root)
        self.assertEqual(check["status"], "issues")
        self.assertTrue(any(i["code"] == "state.orphan" for i in check["issues"]["items"]))
        state_store.delete_state(self.root, "task", "missing-task-id")

        # Corrupt state file
        plan_state_path = state_store.state_path(self.root, "plan", plan["id"])
        plan_state_path.write_text("{not valid json")
        check = vault_check.check_vault(self.root)
        self.assertEqual(check["status"], "issues")
        self.assertTrue(any(i["code"] in ("state.structure", "record.structure") for i in check["issues"]["items"]))

    def test_lifecycle_tracks_state_references_renames_sources_and_cleans_state(self):
        plan = self.planning.create_plan("Жизненный цикл")
        parent = self.planning.create_task("Родитель", direction=self.area)
        child = self.planning.create_task("Дочерняя", direction=self.area)
        for t in (parent, child):
            self.planning.add_task(plan["id"], t["id"])
        rev = self.planning.view(plan["id"])["revision"]
        rev = plan_tree.set_parent(self.planning, plan["id"], child["id"], parent["id"], rev)["revision"]
        plan_scope.set_scope(self.root, plan["id"], "task", child["id"], "Отложено", rev)
        ready = self.progress.set_readiness(
            child["id"], value="75", date="2026-11-23", kind="fact", actor="ai",
            revision=child["revision"], source=self.source,
        )

        # find_references detects JSON state citations and plan parents/scope
        note_refs = lifecycle.find_references(self.root, self.note["id"])
        self.assertTrue(any(r["id"] == child["id"] and "source citation" in r["reason"] for r in note_refs))
        child_refs = lifecycle.find_references(self.root, child["id"])
        self.assertTrue(any(r["id"] == plan["id"] and "marker brain-plan-parent" in r["reason"] for r in child_refs))
        self.assertTrue(any(r["id"] == plan["id"] and "marker plan-scope" in r["reason"] for r in child_refs))

        # rename_record rewrites source.path inside Settings/State/tasks/<id>.json
        renamed = lifecycle.rename_record(self.root, self.note["id"], self.note["revision"], "Протокол итоговый")
        self.assertIn(state_store.relative_path(self.root, "task", child["id"]), renamed["updatedLinks"])
        task_state = state_store.read_state(self.root, "task", child["id"])
        self.assertEqual(task_state["readiness"][0]["source"]["path"], renamed["to"])
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

        # Rename updated child's state file, so the pre-rename revision is properly stale!
        with self.assertRaises(storage.ConflictError):
            lifecycle.archive_record(self.root, child["id"], ready["revision"], force=True)
        fresh_child_rev = self.planning.task(child["id"])["revision"]

        # archive_record moves state file to Archive/State/tasks/
        archived = lifecycle.archive_record(self.root, child["id"], fresh_child_rev, force=True)
        self.assertIn("archivedState", archived)
        self.assertFalse(state_store.has_state(self.root, "task", child["id"]))
        self.assertTrue((self.root / archived["archivedState"]).is_file())

        # delete_record removes state file cleanly on a standalone task
        standalone = self.planning.create_task("Временная", direction=self.area)
        r_s = self.progress.set_readiness(
            standalone["id"], value="10", date="2026-11-23", kind="estimate", actor="manual",
            reason="Черновик", revision=standalone["revision"],
        )
        self.assertTrue(state_store.has_state(self.root, "task", standalone["id"]))
        lifecycle.delete_record(self.root, standalone["id"], r_s["revision"])
        self.assertFalse(state_store.has_state(self.root, "task", standalone["id"]))
        # Only the expected dangling plan member from the forced archive of child remains; zero state.orphan issues.
        issues = vault_check.check_vault(self.root)["issues"]["items"]
        self.assertFalse(any(i["code"].startswith("state.") for i in issues))

    def test_migrate_state_extracts_legacy_markers_preserves_board_and_protects_cited_files(self):
        plan = self.planning.create_plan("Наследие")
        goal = self.okr.create_objective("Цель", plan_id=plan["id"], direction=self.area)
        parent = self.planning.create_task("Шаг 1", direction=self.area)
        child = self.planning.create_task("Шаг 2", direction=self.area)
        kr = self.okr.create("Результат", objective_id=goal["id"], task_ids=[parent["id"], child["id"]])

        # Hand-craft legacy Markdown HTML comments across all 5 migrated domains
        plan_path = self.root / plan["path"]
        plan_path.write_text(
            plan_path.read_text()
            + "\n## Вложенность работ\n\n"
            + f'- Шаг 2 → Шаг 1 <!-- brain-plan-parent: {{"child":"{child["id"]}","parent":"{parent["id"]}"}} -->\n'
            + "\n## Участие строк в плане\n\n"
            + f'- 2026-11-23T10:00:00+00:00 · Шаг 2 · Исключено · пауза <!-- plan-scope: {{"kind":"task","id":"{child["id"]}","title":"Шаг 2","reason":"пауза","updated":"2026-11-23T10:00:00+00:00","actor":"manual"}} -->\n'
        )
        kr_path = self.root / kr["path"]
        kr_path.write_text(
            kr_path.read_text()
            + "\n## Веса связей\n\n"
            + f'- Вклад в цель · вес 1 <!-- okr-edge-weight: {{"kind":"objective","id":"{goal["id"]}"}} -->\n'
            + f'- Задача Шаг 1 · вес 0.5 <!-- okr-edge-weight: {{"kind":"task","id":"{parent["id"]}"}} -->\n'
            + f'- Задача Шаг 2 · вес 0.5 <!-- okr-edge-weight: {{"kind":"task","id":"{child["id"]}"}} -->\n'
        )
        verified_src = self.progress.set_readiness(
            parent["id"], value="75", date="2026-11-23", kind="fact", actor="ai",
            revision=parent["revision"], source=self.source,
        )["readiness"]["source"]
        # Revert parent back to legacy-only Markdown comment so we test full legacy extraction
        state_store.delete_state(self.root, "task", parent["id"])
        clean_src = {k: v for k, v in verified_src.items() if k != "href"}
        legacy_reading = {
            "value": "75", "date": "2026-11-23", "kind": "fact", "actor": "ai",
            "ownerConfirmed": False, "reason": None, "source": clean_src,
        }
        legacy_change = {
            "field": "brief", "actor": "manual", "updated": "2026-11-23T12:00:00+00:00",
            "entryId": None, "before": "", "after": "Старый вывод", "beforeAuthor": None,
            "beforeManual": False, "beforeSources": [], "sources": [], "beforeDate": None, "date": None,
        }
        parent_path = self.root / parent["path"]
        parent_path.write_text(
            parent_path.read_text()
            + "\n## История готовности\n\n"
            + f"- 2026-11-23 · 75% · факт · ИИ <!-- task-readiness: {storage.comment_json(legacy_reading)} -->\n"
            + "\n## История Ганта\n\n"
            + f"<!-- brain-gantt-change: {storage.comment_json(legacy_change)} -->\n"
        )

        # Capture exact baseline board & feedback token BEFORE migration
        board_before = self.okr.board(plan["id"])
        self.assertEqual(board_before["progress"]["value"], "75")
        feedback_before = list(gantt_feedback.GanttFeedback(self.root).pending(plan["id"]))

        # Dry-run via MCP vault_check(action="migrate_state")
        server = mcp_server.SecondBrainMCPServer(self.root)
        dry = server.call_tool("vault_check", {"action": "migrate_state", "apply": False, "strip_markdown": True})
        self.assertFalse(dry["isError"])
        preview = dry["structuredContent"]
        self.assertEqual(preview["stateFilesToWrite"], 3)
        self.assertEqual(preview["stateFilesWritten"], 0)
        self.assertEqual(preview["markersByDomain"], {
            "parents": 1, "scopeHistory": 1, "projectChanges": 0,
            "weights": 3, "measurements": 0, "criteriaEvents": 0,
            "readiness": 1, "scheduleHistory": 0, "dueHistory": 0, "dependencyHistory": 0,
            "wordingHistory": 0, "ganttHistory": 1, "refreshState": 0,
            "appliedInboxEvents": 0, "briefHistory": 0, "entries": 0,
            "linkSections": 0, "ganttEntries": 0, "personFacts": 0,
            "reportSources": 0, "closedSnapshots": 0, "receipts": 0, "historyArchives": 0,
        })
        self.assertFalse(state_store.has_state(self.root, "plan", plan["id"]))

        # Apply + strip_markdown
        applied = server.call_tool("vault_check", {"action": "migrate_state", "apply": True, "strip_markdown": True})
        self.assertFalse(applied["isError"])
        res = applied["structuredContent"]
        self.assertEqual(res["stateFilesWritten"], 3)
        self.assertEqual(res["markdownFilesStripped"], 3)
        self.assertEqual(res["markdownMarkersStripped"], 7)

        # All legacy comment sections are cleanly gone from Markdown
        self.assertNotIn("brain-plan-parent", plan_path.read_text())
        self.assertNotIn("plan-scope", plan_path.read_text())
        self.assertNotIn("okr-edge-weight", kr_path.read_text())
        self.assertNotIn("task-readiness", parent_path.read_text())
        self.assertNotIn("brain-gantt-change", parent_path.read_text())

        # Board progress, exclusions, weights, parents, and feedback tokens match identically!
        board_after = self.okr.board(plan["id"])
        self.assertEqual(board_after["progress"], board_before["progress"])
        self.assertEqual(board_after["plan"]["exclusions"], board_before["plan"]["exclusions"])
        self.assertEqual(
            {i["id"]: i.get("parentId") for i in board_after["items"]},
            {i["id"]: i.get("parentId") for i in board_before["items"]},
        )
        self.assertEqual(
            [row["token"] for row in gantt_feedback.GanttFeedback(self.root).pending(plan["id"])],
            [row["token"] for row in feedback_before],
        )
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

        # Second run is 100% idempotent
        second = state_migrate.migrate_state(self.root, apply=True, strip_markdown=True)
        self.assertEqual(second["stateFilesWritten"], 0)
        self.assertEqual(second["markdownFilesStripped"], 0)

    def test_wave2_eight_domains_legacy_fallback_migration_and_lifecycle(self):
        plan = self.planning.create_plan("Волна 2")
        goal = self.okr.create_objective("Надёжность 2", plan_id=plan["id"], direction=self.area)
        proj_path = storage.create(self.root, "project", "Сервис", "Решили утвердить релиз.", direction=self.area)
        proj = storage.read_record(proj_path)
        task1 = self.planning.create_task("База", project=proj["id"], due="2026-11-25")
        task2 = self.planning.create_task("Синхронизация", project=proj["id"], due="2026-11-28")
        kr = self.okr.create("Скорость ответа", objective_id=goal["id"], unit="мс", target=200, task_ids=[task1["id"]])

        proof_path = storage.create(
            self.root, "note", "Замер стенда",
            "2026-11-22. Измерено 150 мс.\n2026-11-22. Работа завершена 22 ноября 2026 года.\n2026-11-22. Приёмка — да.",
            direction=self.area,
        )
        proof_rec = storage.read_record(proof_path)
        proof_rel = proof_path.relative_to(self.root).as_posix()
        s_metric = {"path": proof_rel, "line": proof_rec["body_start"], "quote": "2026-11-22. Измерено 150 мс."}
        s_done = {"path": proof_rel, "line": proof_rec["body_start"] + 1}
        s_bool = {"path": proof_rel, "line": proof_rec["body_start"] + 2, "quote": "2026-11-22. Приёмка — да."}

        # Exercise all 8 Wave 2 writers -> JSON state, zero HTML comments in MD
        sched = schedule.Schedule(self.root)
        p_comp = sched.preview(task1["id"], "completed", "2026-11-22", actor="ai", sources=[s_done])
        sched.apply(task1["id"], "completed", "2026-11-22", p_comp["revision"], actor="ai", sources=[s_done])

        dl = plan_dates.Deadlines(self.root)
        p_due = dl.preview(task2["id"], "2026-11-30")
        dl.apply(task2["id"], "2026-11-30", p_due["revision"])

        deps = dependencies.Dependencies(self.root)
        deps.link(task2["id"], task1["id"], actor="manual")

        kr_measured = self.okr.measure(kr["id"], value=150, date="2026-11-22", source=s_metric, revision=kr["revision"])
        kr_crit = self.okr.add_criterion(
            kr["id"], title="Приёмка", kind="boolean", revision=kr_measured["revision"], request_id="c-bool"
        )
        cid = kr_crit["criteria"][0]["id"]
        kr_obs = self.okr.observe_criterion(
            kr["id"], cid, value=True, date="2026-11-22", source=s_bool, revision=kr_crit["revision"]
        )
        self.assertTrue(kr_obs["criteria"][0]["met"])

        okr_editing.rename(self.okr, goal["id"], kind="objective", title="Надёжность v2", revision=goal["revision"], actor="manual")

        pm = project_membership.ProjectMembership(self.root)
        plan_rev = self.planning.view(plan["id"])["revision"]
        pm.set(plan["id"], proj["id"], present=True, revision=plan_rev, actor="manual")

        with storage._write_lock(self.root):
            refresh_projects.refresh_projects(self.root)

        # Verify zero Wave 2 HTML comments in Markdown cards
        for rel in (plan["path"], goal["path"], kr["path"], task1["path"], task2["path"], proj_path.relative_to(self.root).as_posix()):
            text = (self.root / rel).read_text(encoding="utf-8")
            for marker in (
                "<!-- brain-schedule:", "<!-- brain-due:", "<!-- brain-dependency-change:",
                "<!-- okr-source:", "<!-- okr-criterion:", "<!-- okr-wording:",
                "<!-- brain-project-change:", "<!-- brain-project-refresh:",
            ):
                self.assertNotIn(marker, text, f"Unexpected {marker} in {rel}")

        # Verify lifecycle find_references and rename_record rewrite source.path across scheduleHistory, measurements, criteriaEvents
        refs = lifecycle.find_references(self.root, proof_rec["id"])
        ref_ids = {r["id"] for r in refs}
        self.assertIn(task1["id"], ref_ids)
        self.assertIn(kr["id"], ref_ids)

        renamed = lifecycle.rename_record(self.root, proof_rec["id"], proof_rec["revision"], "Замер финальный")
        self.assertIn(state_store.relative_path(self.root, "task", task1["id"]), renamed["updatedLinks"])
        self.assertIn(state_store.relative_path(self.root, "key_result", kr["id"]), renamed["updatedLinks"])
        self.assertEqual(state_store.read_state(self.root, "task", task1["id"])["scheduleHistory"][0]["sources"][0]["path"], renamed["to"])
        self.assertEqual(state_store.read_state(self.root, "key_result", kr["id"])["measurements"][0]["source"]["path"], renamed["to"])
        self.assertEqual(state_store.read_state(self.root, "key_result", kr["id"])["criteriaEvents"][1]["source"]["path"], renamed["to"])
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

        # Now convert all 8 domains into legacy Markdown comments, delete JSON state, and test legacy fallback + migration!
        sched_entry = state_store.read_state(self.root, "task", task1["id"])["scheduleHistory"][0]
        due_entry = state_store.read_state(self.root, "task", task2["id"])["dueHistory"][0]
        dep_entry = state_store.read_state(self.root, "task", task2["id"])["dependencyHistory"][0]
        meas_entry = state_store.read_state(self.root, "key_result", kr["id"])["measurements"][0]
        crit_events = state_store.read_state(self.root, "key_result", kr["id"])["criteriaEvents"]
        wording_entry = state_store.read_state(self.root, "objective", goal["id"])["wordingHistory"][0]
        proj_change = state_store.read_state(self.root, "plan", plan["id"])["projectChanges"][0]
        proj_state = state_store.read_state(self.root, "project", proj["id"])
        refresh_st = proj_state["refreshState"]
        proj_entries = proj_state.get("entries")

        for k, eid in (
            ("task", task1["id"]), ("task", task2["id"]), ("key_result", kr["id"]),
            ("objective", goal["id"]), ("plan", plan["id"]), ("project", proj["id"]),
        ):
            state_store.delete_state(self.root, k, eid)
        if proj_entries:
            state_store.write_domains(self.root, "project", proj["id"], {"entries": proj_entries})

        t1_path = self.root / task1["path"]
        t1_path.write_text(
            t1_path.read_text()
            + "\n## История дат\n\n"
            + f"- Факт завершения: не указано → 2026-11-22 <!-- brain-schedule: {storage.comment_json(sched_entry)} -->\n"
        )
        t2_path = self.root / task2["path"]
        t2_path.write_text(
            t2_path.read_text()
            + "\n## История сроков\n\n"
            + f"- Срок: 2026-11-28 → 2026-11-30 <!-- brain-due:{due_entry['revision']} -->\n"
            + "\n## История связей\n\n"
            + f"- 2026-11-22 10:00 UTC · владелец · Добавлен предшественник База <!-- brain-dependency-change: {storage.comment_json(dep_entry)} -->\n"
        )
        kr_path = self.root / kr["path"]
        crit_dir = kr_path.parent.relative_to(self.root).as_posix()
        c_def = crit_events[0]
        c_obs = {**crit_events[1], "directory": crit_dir}
        kr_path.write_text(
            kr_path.read_text()
            + "\n## Измерения\n\n<!-- okr-measurements -->\n"
            + f"- 2026-11-22 · 150 мс · [Замер](../Notes/Замер.md) <!-- okr-source: {storage.comment_json(meas_entry['source'])} -->\n"
            + "<!-- /okr-measurements -->\n"
            + "\n## Критерии результата\n\n<!-- okr-criteria -->\n"
            + okr_criteria._row(c_def, c_def) + "\n"
            + okr_criteria._row(c_obs, c_def) + "\n"
            + "<!-- /okr-criteria -->\n"
        )
        goal_path = self.root / goal["path"]
        ambiguous_line = "- 2026-01-01 · Владелец · Старая цель → Надёжность 2"
        goal_path.write_text(
            goal_path.read_text()
            + "\n## История формулировок\n\n<!-- okr-wording-history -->\n"
            + ambiguous_line + "\n"
            + wording_entry["text"] + " <!-- okr-wording: manual -->\n"
            + "<!-- /okr-wording-history -->\n"
        )
        plan_path = self.root / plan["path"]
        plan_path.write_text(
            plan_path.read_text()
            + "\n## История выбора проектов и работ\n\n"
            + f"- 2026-11-22 10:00 UTC · владелец · Включён проект Сервис <!-- brain-project-change: {storage.comment_json(proj_change)} -->\n"
        )
        proj_path.write_text(
            proj_path.read_text()
            + f"<!-- brain-project-refresh: {storage.comment_json(refresh_st)} -->\n"
        )

        # Capture exact baselines from legacy Markdown fallback BEFORE migration
        fb_before = list(gantt_feedback.GanttFeedback(self.root).pending(plan["id"]))
        pf_before = project_feedback.ProjectFeedback(self.root).pending(plan["id"])
        kr_before = self.okr.show(kr["id"])
        sched_before = sched.history(task1["id"])
        due_before = dl.history(task2["id"])
        dep_before = deps.history(task2["id"])

        # Dry-run & apply full migration + strip
        dry = state_migrate.migrate_state(self.root, apply=False, strip_markdown=True)
        self.assertEqual(dry["markersByDomain"]["scheduleHistory"], 1)
        self.assertEqual(dry["markersByDomain"]["dueHistory"], 1)
        self.assertEqual(dry["markersByDomain"]["dependencyHistory"], 1)
        self.assertEqual(dry["markersByDomain"]["measurements"], 1)
        self.assertEqual(dry["markersByDomain"]["criteriaEvents"], 2)
        self.assertEqual(dry["markersByDomain"]["wordingHistory"], 1)
        self.assertEqual(dry["markersByDomain"]["projectChanges"], 1)
        self.assertEqual(dry["markersByDomain"]["refreshState"], 1)

        applied = state_migrate.migrate_state(self.root, apply=True, strip_markdown=True)
        self.assertEqual(applied["stateFilesWritten"], 6)
        self.assertEqual(applied["markdownFilesStripped"], 6)
        self.assertEqual(applied["stripSkipped"], [])

        # Ambiguous unmarked legacy wording line was safely preserved while marked line was stripped!
        self.assertIn(ambiguous_line, goal_path.read_text())
        self.assertNotIn("<!-- okr-wording: manual -->", goal_path.read_text())
        self.assertNotIn("<!-- brain-schedule:", t1_path.read_text())
        self.assertNotIn("<!-- brain-due:", t2_path.read_text())
        self.assertNotIn("<!-- brain-dependency-change:", t2_path.read_text())
        self.assertNotIn("<!-- okr-measurements -->", kr_path.read_text())
        self.assertNotIn("<!-- okr-criteria -->", kr_path.read_text())
        self.assertNotIn("<!-- brain-project-change:", plan_path.read_text())
        self.assertNotIn("<!-- brain-project-refresh:", proj_path.read_text())

        # Exact parity after migration (tokens, histories, KR criteria, refresh idempotency)
        self.assertEqual([r["token"] for r in gantt_feedback.GanttFeedback(self.root).pending(plan["id"])], [r["token"] for r in fb_before])
        self.assertEqual([r["token"] for r in project_feedback.ProjectFeedback(self.root).pending(plan["id"])], [r["token"] for r in pf_before])
        kr_after = self.okr.show(kr["id"])
        self.assertEqual((kr_after["measurement"]["value"], kr_after["criteria"][0]["met"]),
                         (kr_before["measurement"]["value"], kr_before["criteria"][0]["met"]))
        self.assertEqual(len(sched.history(task1["id"])), len(sched_before))
        self.assertEqual([(c["before"], c["after"], c["revision"]) for c in dl.history(task2["id"])],
                         [(c["before"], c["after"], c["revision"]) for c in due_before])
        self.assertEqual([(c["action"], c["predecessor"]) for c in deps.history(task2["id"])],
                         [(c["action"], c["predecessor"]) for c in dep_before])
        with storage._write_lock(self.root):
            self.assertEqual(refresh_projects.refresh_projects(self.root)["changed"], 0)
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

        # Idempotent on second migration run
        second = state_migrate.migrate_state(self.root, apply=True, strip_markdown=True)
        self.assertEqual((second["stateFilesWritten"], second["markdownFilesStripped"]), (0, 0))

    def test_stage1_inbox_markers_and_brief_history_in_state_with_composite_revisions_and_migration(self):
        import hashlib
        from second_brain import batch, project_updates, routing, workspace

        area_path = storage.create(self.root, "direction", "Парфюмерия")
        area = storage.read_record(area_path)
        proj_path = storage.create(self.root, "project", "Зимняя капсула", "Базовая заметка.\n", direction=area["id"])
        proj = storage.read_record(proj_path)
        note_path = storage.create(self.root, "note", "Дегустация", "2026-12-01 Выбран ветивер для базы.\n", direction=area["id"])
        note = storage.read_record(note_path)

        # 1. Brief updates write briefHistory to Settings/State/projects/<id>.json, not Markdown
        src = {"path": note_path.relative_to(self.root).as_posix(), "line": note["body_start"], "quote": "2026-12-01 Выбран ветивер для базы."}
        first_brief = project_updates.write_update(
            self.root, proj["id"], field="brief", text="Ветивер утверждён.", sources=[src], revision=proj["revision"]
        )
        second_brief = project_updates.write_update(
            self.root, proj["id"], field="brief", text="Ветивер и кедр утверждены.", sources=[src], revision=first_brief["revision"]
        )
        self.assertNotIn("## История сводки проекта", proj_path.read_text(encoding="utf-8"))
        self.assertNotIn("<!-- brain-project-brief-change:", proj_path.read_text(encoding="utf-8"))
        st = state_store.read_state(self.root, "project", proj["id"])
        self.assertEqual(len(st["briefHistory"]), 2)
        self.assertEqual(st["briefHistory"][-1]["before"]["text"], "Ветивер утверждён.")

        # 2. Composite revision works cleanly through Workspace & MCP record_get/record_write
        ws = workspace.Workspace(self.root)
        detail = ws.get_record(proj["id"])
        self.assertEqual(detail["revision"], second_brief["revision"])
        self.assertNotEqual(detail["revision"], storage.read_record(proj_path)["revision"])
        server = mcp_server.SecondBrainMCPServer(self.root)
        mcp_rec = server.call_tool("record_get", {"id": proj["id"]})["structuredContent"]
        self.assertEqual(mcp_rec["revision"], detail["revision"])
        edited = server.call_tool("record_write", {
            "action": "edit", "id": proj["id"], "revision": mcp_rec["revision"], "status": "в работе"
        })["structuredContent"]
        self.assertNotEqual(edited["revision"], mcp_rec["revision"])

        # 3. Inbox apply writes appliedInboxEvents to Settings/State/ with zero YAML header markers and zero line shift
        base_line_before = proj_path.read_text(encoding="utf-8").splitlines().index("Базовая заметка.") + 1
        rt = routing.Routing(self.root)
        rule = rt.set_rule(area["id"], "Вести события и статусы.", ["status", "event", "summary"], [])
        raw_inbox = "2026-12-02 Статус готов. Закуплены сэмплы ветивера.\n"
        (self.root / "Inbox" / "проба.md").write_text(raw_inbox, encoding="utf-8")
        bt = batch.Batch(self.root)
        item, = bt.pending()
        res = bt.apply({
            "path": item["path"], "revision": item["revision"],
            "actions": [
                {"kind": "project", "direction": area["id"], "project": proj["id"], "field": "status",
                 "value": "готов", "line": 1, "quote": "Статус готов.", "expected_revision": edited["revision"],
                 "rule_revision": rule["revision"]},
                {"kind": "project_event", "direction": area["id"], "project": proj["id"], "line": 1,
                 "quote": "2026-12-02 Статус готов. Закуплены сэмплы ветивера.", "date": "2026-12-02",
                 "text": "Закуплены сэмплы ветивера.", "summary": "Сэмплы ветивера закуплены.",
                 "expected_revision": edited["revision"], "rule_revision": rule["revision"]},
            ],
        })
        self.assertEqual(res["triage"], [])
        self.assertEqual(len(res["applied"]), 2)
        proj_text = proj_path.read_text(encoding="utf-8")
        self.assertNotIn("# inbox-event", proj_text)
        self.assertNotIn("# inbox-change", proj_text)
        self.assertEqual(proj_text.splitlines().index("Базовая заметка.") + 1, base_line_before)
        st = state_store.read_state(self.root, "project", proj["id"])
        self.assertEqual(len(st["appliedInboxEvents"]), 2)
        self.assertEqual(len(st["briefHistory"]), 3)
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

        # 4. Lifecycle rename updates source.path inside briefHistory as well
        renamed_note = lifecycle.rename_record(self.root, note["id"], note["revision"], "Дегустация финал")
        self.assertIn(state_store.relative_path(self.root, "project", proj["id"]), renamed_note["updatedLinks"])
        st_after_rename = state_store.read_state(self.root, "project", proj["id"])
        self.assertEqual(st_after_rename["briefHistory"][1]["before"]["sources"][0]["path"], renamed_note["to"])

        # 5. Legacy fallback & migration + strip_markdown (plus citation-safe header skip)
        leg_path = storage.create(self.root, "project", "Наследие", "Строка в теле.\n", direction=area["id"])
        leg = storage.read_record(leg_path)
        leg_key = hashlib.sha256(b"legacy-key").hexdigest()
        leg_sig = hashlib.sha256(b"legacy-sig").hexdigest()
        leg_md_hash = hashlib.sha256(leg_path.read_bytes()).hexdigest()
        leg_change = {"before": {"text": "Старая сводка.", "author": "manual", "sources": [], "date": None},
                      "after": "Новая сводка.", "actor": "manual", "updated": "2026-11-25T10:00:00+00:00"}
        leg_raw = leg_path.read_text(encoding="utf-8").replace(
            "---\nСтрока в теле.",
            f"# inbox-event {leg_key} {leg_sig} {leg_md_hash} updated\n---\nСтрока в теле.",
            1,
        ) + "\n## История сводки проекта\n" + project_updates._HISTORY + storage.comment_json(leg_change) + " -->\n"
        leg_path.write_text(leg_raw, encoding="utf-8")

        dry = state_migrate.migrate_state(self.root, apply=False, strip_markdown=True)
        self.assertEqual(dry["markersByDomain"]["appliedInboxEvents"], 1)
        self.assertEqual(dry["markersByDomain"]["briefHistory"], 1)
        applied = state_migrate.migrate_state(self.root, apply=True, strip_markdown=True)
        self.assertEqual(applied["stripSkipped"], [])
        cleaned = leg_path.read_text(encoding="utf-8")
        self.assertNotIn("# inbox-event", cleaned)
        self.assertNotIn("## История сводки проекта", cleaned)
        self.assertNotIn("<!-- brain-project-brief-change:", cleaned)
        leg_state = state_store.read_state(self.root, "project", leg["id"])
        self.assertIn(f"event:{leg_key}", leg_state["appliedInboxEvents"])
        self.assertEqual(leg_state["briefHistory"][0]["after"], "Новая сводка.")
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

        # 5b. Citation-safe stripping vs automatic SHA-256 citation rebinding in Settings/State/
        cited_text = "2026-11-25 — готовность 50%, важное решение."
        cited_path = storage.create(self.root, "project", "Цитируемый", f"{cited_text}\n", direction=area["id"])
        cited_rec = storage.read_record(cited_path)
        cited_rel = cited_path.relative_to(self.root).as_posix()
        c_key = hashlib.sha256(b"cited-key").hexdigest()
        c_sig = hashlib.sha256(b"cited-sig").hexdigest()
        c_md = hashlib.sha256(cited_path.read_bytes()).hexdigest()
        cited_path.write_text(
            cited_path.read_text(encoding="utf-8").replace(
                f"---\n{cited_text}",
                f"# inbox-event {c_key} {c_sig} {c_md} updated\n---\n{cited_text}",
                1,
            ),
            encoding="utf-8",
        )
        cited_line = cited_path.read_text(encoding="utf-8").splitlines().index(cited_text) + 1
        # Add citations stored in Settings/State/ (project entry + task readiness)
        other_path = storage.create(self.root, "project", "Ссылающийся", direction=area["id"])
        other_rec = storage.read_record(other_path)
        project_updates.write_update(
            self.root, other_rec["id"], field="event", text="Ссылка на решение.",
            sources=[{"path": cited_rel, "line": cited_line, "quote": cited_text}],
            revision=other_rec["revision"],
        )
        t_ref = self.planning.create_task("Проверить решение", direction=area["id"], project=cited_rec["id"])
        self.progress.set_readiness(
            t_ref["id"], value="50", date="2026-11-25", kind="fact", actor="ai",
            revision=t_ref["revision"],
            source={"path": cited_rel, "line": cited_line, "quote": cited_text},
        )

        # With rebind_citations=False, stripping is conservatively skipped with cited_line
        mig_no_rebind = state_migrate.migrate_state(
            self.root, apply=True, strip_markdown=True, rebind_citations=False
        )
        self.assertTrue(any(s["path"] == cited_rel and s["reason"] == "cited_line" for s in mig_no_rebind["stripSkipped"]))
        self.assertIn(f"# inbox-event {c_key}", cited_path.read_text(encoding="utf-8"))
        self.assertIn(f"event:{c_key}", state_store.read_state(self.root, "project", cited_rec["id"])["appliedInboxEvents"])
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

        # With rebind_citations=True (default), Settings/State/ citations are atomically rebound & verified
        mig_rebound = state_migrate.migrate_state(self.root, apply=True, strip_markdown=True)
        self.assertEqual(mig_rebound["stripSkipped"], [])
        self.assertGreaterEqual(mig_rebound["citationsRebound"], 2)
        self.assertNotIn(f"# inbox-event {c_key}", cited_path.read_text(encoding="utf-8"))
        new_cited_line = cited_path.read_text(encoding="utf-8").splitlines().index(cited_text) + 1
        self.assertEqual(new_cited_line, cited_line - 1)
        t_state = state_store.read_state(self.root, "task", t_ref["id"])
        self.assertEqual(t_state["readiness"][0]["source"]["line"], new_cited_line)
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

        # External sealed Markdown citation (e.g. in Reports/) still blocks stripping even with rebind_citations=True
        sealed_path = storage.create(self.root, "project", "В отчёте", "Цитируемая строка отчёта.\n", direction=area["id"])
        sealed_rec = storage.read_record(sealed_path)
        sealed_rel = sealed_path.relative_to(self.root).as_posix()
        s_key = hashlib.sha256(b"sealed-key").hexdigest()
        s_sig = hashlib.sha256(b"sealed-sig").hexdigest()
        s_md = hashlib.sha256(sealed_path.read_bytes()).hexdigest()
        sealed_path.write_text(
            sealed_path.read_text(encoding="utf-8").replace(
                "---\nЦитируемая строка отчёта.",
                f"# inbox-event {s_key} {s_sig} {s_md} updated\n---\nЦитируемая строка отчёта.",
                1,
            ),
            encoding="utf-8",
        )
        sealed_line = sealed_path.read_text(encoding="utf-8").splitlines().index("Цитируемая строка отчёта.") + 1
        (self.root / "Reports").mkdir(exist_ok=True)
        rep_src = json.dumps({"path": sealed_rel, "line": sealed_line, "quote": "Цитируемая строка отчёта."}, ensure_ascii=False)
        (self.root / "Reports/Issue.md").write_text(
            f"# Выпуск\n\n<!-- report-source: {rep_src} -->\n",
            encoding="utf-8",
        )
        mig_sealed = state_migrate.migrate_state(self.root, apply=True, strip_markdown=True, rebind_citations=True)
        self.assertTrue(any(s["path"] == sealed_rel and s["reason"] == "cited_line" for s in mig_sealed["stripSkipped"]))
        self.assertIn(f"# inbox-event {s_key}", sealed_path.read_text(encoding="utf-8"))
        (self.root / "Reports/Issue.md").unlink()
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

        # 6. Direction bucket also participates in state_store, composite revision, and vault_check
        state_store.write_domain(self.root, "direction", area["id"], "briefHistory", [leg_change])
        area_detail = ws.get_record(area["id"])
        self.assertNotEqual(area_detail["revision"], storage.read_record(area_path)["revision"])
        area_edited = ws.edit_record({"id": area["id"], "revision": area_detail["revision"], "aliases": ["Ароматы"]})
        self.assertEqual(area_edited["aliases"], ["Ароматы"])
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)


if __name__ == "__main__":
    unittest.main()
