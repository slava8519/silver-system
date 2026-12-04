"""Tests for canonical Settings/State/ JSON persistence, legacy fallback, lifecycle, check, and migration."""

import json
from pathlib import Path
import tempfile
import unittest

from second_brain import (
    cycles,
    gantt,
    gantt_feedback,
    gantt_groups,
    lifecycle,
    mcp_server,
    okr,
    okr_progress,
    plan_scope,
    plan_tree,
    planning,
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
            "parents": 1, "scopeHistory": 1, "weights": 3, "readiness": 1, "ganttHistory": 1,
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


if __name__ == "__main__":
    unittest.main()
