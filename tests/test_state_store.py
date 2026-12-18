"""Tests for canonical Settings/State/ JSON persistence, lifecycle, and check."""

from pathlib import Path
import tempfile
import unittest

from second_brain import mcp_server
from second_brain.core import (
    state_store,
    storage,
)
from second_brain.vault import api as lifecycle
from second_brain.vault import api as vault_check
from second_brain.okr import okr, okr_editing, okr_progress
from second_brain.planning import api as dependencies
from second_brain.planning import api as gantt
from second_brain.planning import api as plan_dates
from second_brain.planning import api as plan_scope
from second_brain.planning import api as plan_tree_core
from second_brain.planning import api as planning
from second_brain.planning import api as schedule
from second_brain.projects import api as project_membership
from second_brain.projects import api as refresh_projects

if __package__:
    from .state_test_helpers import delete_state
else:
    from state_test_helpers import delete_state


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
        support = self.planning.create_task("Настроить стенд", direction=self.area)
        plan = self.planning.add_task(plan["id"], support["id"])

        plan_md_before = (self.root / plan["path"]).read_bytes()
        kr_md_before = (self.root / kr["path"]).read_bytes()
        task_md_before = (self.root / child["path"]).read_bytes()

        # 1. Plan parent hierarchy -> Settings/State/plans/<id>.json
        with self.assertRaisesRegex(ValueError, "Инициатива уже связана"):
            plan_tree_core.set_parent(self.planning, plan["id"], child["id"], parent["id"], plan["revision"])
        r_parent = plan_tree_core.set_parent(self.planning, plan["id"], support["id"], parent["id"], plan["revision"])
        self.assertNotEqual(r_parent["revision"], plan["revision"])
        self.assertEqual((self.root / plan["path"]).read_bytes(), plan_md_before)
        with self.assertRaises(storage.ConflictError):
            plan_tree_core.set_parent(self.planning, plan["id"], support["id"], None, plan["revision"])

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
        self.assertEqual(plan_state["parents"], {support["id"]: parent["id"]})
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
        delete_state(self.root, "task", "missing-task-id")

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
        rev = plan_tree_core.set_parent(self.planning, plan["id"], child["id"], parent["id"], rev)["revision"]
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

    def test_wave2_eight_domains_state_persistence_and_lifecycle(self):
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

        with storage.write_lock(self.root):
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

    def test_stage1_inbox_markers_and_brief_history_in_state_with_composite_revisions(self):
        from second_brain.vault import api as workspace
        from second_brain.projects import api as project_updates
        from second_brain.inbox import api as batch
        from second_brain.inbox import api as routing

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

        # 5. Direction bucket also participates in state_store, composite revision, and vault_check
        sample_change = {
            "before": {"text": "Старая сводка.", "author": "manual", "sources": [], "date": None},
            "after": "Новая сводка.",
            "actor": "manual",
            "updated": "2026-11-25T10:00:00+00:00",
        }
        state_store.write_domain(self.root, "direction", area["id"], "briefHistory", [sample_change])
        area_detail = ws.get_record(area["id"])
        self.assertNotEqual(area_detail["revision"], storage.read_record(area_path)["revision"])
        area_edited = ws.edit_record({"id": area["id"], "revision": area_detail["revision"], "aliases": ["Ароматы"]})
        self.assertEqual(area_edited["aliases"], ["Ароматы"])
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)


if __name__ == "__main__":
    unittest.main()
