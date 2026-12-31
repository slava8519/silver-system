"""Regression tests for Wave 1 backend P0 fixes (P0-3, P0-4, P0-5, P0-6, P0-7)."""

from __future__ import annotations

import ast
import inspect
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import unquote
import unittest
from unittest.mock import patch

from second_brain.core import api as core_api, state_store, storage
from second_brain.inbox import batch_apply, batch_models, intake_history, recovery_store, staged_overlay
from second_brain.inbox.api import CardQuestions
from second_brain.interfaces.cli import runner as cli_runner
from second_brain.interfaces.mcp.mcp_schemas import mcp_tools_planning, mcp_tools_planning_ext
from second_brain.interfaces.web import webserver
from second_brain.okr import api as okr_api
from second_brain.planning import api as planning_api
from second_brain.reports import api as reports_api
from second_brain.search import index_sources
from second_brain.vault import (
    api as vault_api,
    check_records,
    context_targets,
    ops_okr_helpers,
    record_registry,
    state_sync,
)
from second_brain.vault.lifecycle import archive_delete, common as lifecycle_common, rename_move
from second_brain.work import api as work_api


def _non_docstring_string_literals(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    docstring_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                docstring_ids.add(id(first.value))
    literals: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstring_ids:
            literals.append(node.value)
    return literals


class Wave1BackendRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = storage.initialize(self.base / "vault")
        self.state_home = self.base / "state_home"
        env_patch = patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(self.state_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def test_p0_3_state_bucket_helpers_and_zero_inbox_hardcodes(self) -> None:
        self.assertEqual(core_api.STATE_DIR, "Settings/State")
        self.assertEqual(core_api.HISTORY_LINKS_REL_DIR, "Settings/State/history_links")
        self.assertEqual(core_api.HISTORY_CORRECTIONS_REL_DIR, "Settings/State/history_corrections")
        self.assertEqual(core_api.state_bucket_rel_dir("card_question"), "Settings/State/questions")
        self.assertEqual(core_api.state_bucket_rel_dir("key_result"), "Settings/State/key_results")
        self.assertEqual(core_api.state_bucket_rel_dir("objective"), "Settings/State/objectives")
        for kind, bucket in state_store.BUCKETS.items():
            self.assertEqual(core_api.state_bucket_rel_dir(kind), f"Settings/State/{bucket}")
        with self.assertRaises(ValueError):
            core_api.state_bucket_rel_dir("nonexistent_kind")

        self.assertIn("Plans/OKR", staged_overlay._MIRROR_DIRS)
        self.assertIn("Plans/OKR/Objectives", staged_overlay._MIRROR_DIRS)
        self.assertIn("Settings/State/questions", staged_overlay._MIRROR_DIRS)
        self.assertNotIn("Objectives", staged_overlay._MIRROR_DIRS)
        self.assertNotIn("KeyResults", staged_overlay._MIRROR_DIRS)
        self.assertNotIn("Settings/State/card_questions", staged_overlay._MIRROR_DIRS)

        for mod in (staged_overlay, recovery_store, batch_models, batch_apply, intake_history):
            assert mod.__file__ is not None
            mod_path = Path(mod.__file__).resolve()
            offenders = [lit for lit in _non_docstring_string_literals(mod_path) if "Settings/State" in lit]
            self.assertEqual(offenders, [], f"Found raw Settings/State literals in {mod_path.name}: {offenders}")

    def test_p0_3_staged_vault_view_mirrors_card_questions_and_okrs_once(self) -> None:
        dir_path = storage.create(self.root, "direction", "ИТ-платформа")
        dir_id = storage.read_record(dir_path)["id"]
        p1_path = storage.create(
            self.root, "project", "Шлюз API", "Релиз намечен на 2026-11-10.\n", direction=dir_id, due="2026-11-10",
        )
        p2_path = storage.create(
            self.root, "project", "Клиент SDK", "Интеграция со шлюзом к 2026-11-25.\n", direction=dir_id, due="2026-11-25",
        )
        p1_rec = storage.read_record(p1_path, include_raw=True)
        p2_rec = storage.read_record(p2_path, include_raw=True)

        question = CardQuestions(self.root).ask({
            "reason": "Какая дата интеграции действует для релиза?",
            "sources": [
                {"id": p1_rec["id"], "line": p1_rec["field_lines"]["due"], "quote": "2026-11-10", "revision": p1_rec["revision"]},
                {"id": p2_rec["id"], "line": p2_rec["field_lines"]["due"], "quote": "2026-11-25", "revision": p2_rec["revision"]},
            ],
        })
        q_rel = state_store.relative_path(self.root, "card_question", question["id"])
        self.assertTrue(q_rel.startswith("Settings/State/questions/"))
        self.assertTrue((self.root / q_rel).is_file())

        plan = planning_api.Planning(self.root).create_plan("Q4 2026")
        okr_svc = okr_api.KeyResults(self.root)
        obj = okr_svc.create_objective("Надёжность API", plan_id=plan["id"], direction=dir_id)
        kr = okr_svc.create("Снизить ошибки 5xx", objective_id=obj["id"], unit="%", target="0.1")
        obj_rel = lifecycle_common.locate_managed_card(self.root, obj["id"])[0].relative_to(self.root).as_posix()
        kr_rel = lifecycle_common.locate_managed_card(self.root, kr["id"])[0].relative_to(self.root).as_posix()
        self.assertTrue(obj_rel.startswith("Plans/OKR/Objectives/"))
        self.assertTrue(kr_rel.startswith("Plans/OKR/"))

        (self.root / "Inbox/note.md").write_text("# Заметка\nСтрока для разбора.\n", encoding="utf-8")

        write_counts: dict[str, int] = {}
        orig_write_bytes = Path.write_bytes

        def counting_write_bytes(path_obj: Path, data: bytes) -> int:
            key = path_obj.as_posix()
            write_counts[key] = write_counts.get(key, 0) + 1
            return orig_write_bytes(path_obj, data)

        with patch.object(Path, "write_bytes", autospec=True, side_effect=counting_write_bytes):
            with staged_overlay.StagedVaultView(
                self.root, "draft-p0-3", 0, overlay={"deleted": [], "files": {}},
            ) as view:
                assert view.stage is not None
                staged_questions = CardQuestions(view.stage).items()
                self.assertEqual([item["id"] for item in staged_questions], [question["id"]])
                self.assertEqual(staged_questions[0]["status"], "open")

                staged_okr = okr_api.KeyResults(view.stage)
                self.assertEqual([g["id"] for g in staged_okr.iter_objectives()], [obj["id"]])
                self.assertEqual([rec["id"] for _, _, rec, _ in staged_okr.entries()], [kr["id"]])

                for rel in (obj_rel, kr_rel, q_rel):
                    staged_file = (view.stage / rel).as_posix()
                    self.assertEqual(write_counts.get(staged_file), 1, f"Expected single copy for {rel}")

        draft = vault_api.create_draft(self.root, scenario="inbox_batch", intent="OKR catalog check")
        chunk = vault_api.prepare_inbox_draft_chunk(
            self.root, draft_id=draft["draftId"], generation=0, path="Inbox/note.md", include_krs=True,
        )
        self.assertTrue(any(item["title"] == "Снизить ошибки 5xx" for item in chunk.get("keyResults", ())))

    def test_p0_4_kr_kind_and_plan_order_canonical_in_work_api(self) -> None:
        self.assertIs(work_api.KR_KIND_BAND_ORDER, okr_api.KR_KIND_BAND_ORDER)
        self.assertIs(work_api.effective_kr_kind, okr_api.effective_kr_kind)
        self.assertIs(work_api.sort_objective_results, okr_api.sort_objective_results)
        self.assertIs(work_api.sort_plan_board, okr_api.sort_plan_board)

        # outcome.mode takes precedence over stale krKind
        stale_deadline: dict[str, Any] = {"id": "kr-1", "krKind": "deadline", "outcome": {"mode": "monthly_metric"}}
        self.assertEqual(work_api.effective_kr_kind(stale_deadline["outcome"], (), stale_deadline), "monthly_metric")

        # resolutionHistory[-1] == "cancelled" excludes monthly criterion from metric classification
        cancelled_hist_crit = [{
            "id": "c-1",
            "kind": "numeric",
            "period": "month",
            "mode": "every",
            "resolutionHistory": [{"date": "2026-10-15", "status": "cancelled"}],
        }]
        self.assertEqual(
            work_api.effective_kr_kind({"mode": "metric"}, cancelled_hist_crit, {"id": "kr-2"}),
            "quarterly_metric",
        )

        # Board sorting and outline share identical band ordering even when krKind is stale
        objectives = [{
            "id": "obj-1",
            "title": "Цель 1",
            "results": [
                {
                    "id": "kr-deadline",
                    "title": "Сроковый КР",
                    "krKind": "deadline",
                    "outcome": {"mode": "deadline", "due": "2026-12-20"},
                    "criteria": [],
                    "taskIds": [],
                },
                {
                    "id": "kr-cancelled-monthly",
                    "title": "Квартальный после отмены месячного критерия",
                    "outcome": {"mode": "metric"},
                    "criteria": cancelled_hist_crit,
                    "taskIds": [],
                },
                {
                    "id": "kr-override-monthly",
                    "title": "Ежемесячный поверх старого krKind",
                    "krKind": "deadline",
                    "outcome": {"mode": "monthly_metric"},
                    "criteria": [],
                    "taskIds": [],
                },
            ],
        }]
        # Without planOrder, legacy order is preserved untouched
        self.assertEqual(
            [r["id"] for r in work_api.sort_plan_board(objectives, None)[0]["results"]],
            ["kr-deadline", "kr-cancelled-monthly", "kr-override-monthly"],
        )
        # With planOrder present, bands are [monthly_metric, quarterly_metric, deadline]
        plan_order = {"objectiveOrder": ["obj-1"], "resultOrder": {"obj-1": ["kr-deadline", "kr-cancelled-monthly", "kr-override-monthly"]}}
        sorted_board = work_api.sort_plan_board(objectives, plan_order)
        expected_ids = ["kr-override-monthly", "kr-cancelled-monthly", "kr-deadline"]
        self.assertEqual([r["id"] for r in sorted_board[0]["results"]], expected_ids)

        tree = work_api.outline({"items": [], "objectives": objectives, "planOrder": plan_order})
        outline_kr_ids = [entry["id"] for entry in tree if entry["kind"] == "result"]
        self.assertEqual(outline_kr_ids, expected_ids)

    def test_p0_5_record_registry_weekly_review_and_search_parity(self) -> None:
        expected_weekly = (*storage.WEEKLY_REPORT_FIELDS, "closed_at")
        self.assertEqual(core_api.WEEKLY_REVIEW_FIELDS, expected_weekly)
        self.assertEqual(record_registry.WEEKLY_REVIEW_FIELDS, expected_weekly)
        self.assertEqual(record_registry.RECORD_OPTIONAL_SCALARS["weekly_review"], expected_weekly)

        # All 5 vault consumers use the unified registry
        self.assertEqual(check_records._FIELDS, record_registry.RECORD_OPTIONAL_SCALARS)
        self.assertEqual(state_sync._CARD_FIELDS, record_registry.RECORD_OPTIONAL_SCALARS)
        self.assertEqual(context_targets._OPTIONAL_SCALARS, record_registry.RECORD_OPTIONAL_SCALARS)
        self.assertEqual(lifecycle_common.ALL_TYPES, record_registry.RECORD_OPTIONAL_SCALARS)
        for kind in ("weekly_review", "report_series", "report_template"):
            self.assertIn(kind, lifecycle_common.ALL_TYPES)

        # ARCHIVE_SCOPES is derived automatically from RECORD_SCOPES
        for kind, folders in record_registry.RECORD_SCOPES.items():
            if kind == "report_template":
                self.assertNotIn(kind, record_registry.ARCHIVE_SCOPES)
            else:
                self.assertEqual(record_registry.ARCHIVE_SCOPES[kind], tuple(f"Archive/{f}" for f in folders))

        # Strict parity between vault/record_registry.py and search/index_sources.py
        expected_indexed_kinds = {
            "direction", "note", "project", "task", "plan",
            "objective", "key_result", "gantt_group", "report_issue", "weekly_review",
        }
        self.assertEqual(set(index_sources.INDEX_SCALARS_BY_KIND), expected_indexed_kinds)
        for kind in expected_indexed_kinds:
            self.assertEqual(
                index_sources.INDEX_SCALARS_BY_KIND[kind],
                record_registry.RECORD_OPTIONAL_SCALARS[kind],
                f"Scalar mismatch for {kind}",
            )

        # parse_any_card recognizes weekly_review, report_series, report_template while archive/delete stay blocked
        wr_path = self.root / "Reports/Weekly-Q4.md"
        wr_raw = (
            "---\n"
            "id: wr-q4-1\n"
            "type: weekly_review\n"
            "schema_version: 1\n"
            "title: Недельный обзор Q4\n"
            "plan_id: plan-q4\n"
            "period_start: 2026-10-05\n"
            "period_end: 2026-10-11\n"
            "timezone: UTC\n"
            "closed_at: 2026-10-12T10:00:00+00:00\n"
            "---\n\n# Недельный обзор Q4\n"
        ).encode("utf-8")
        wr_path.write_bytes(wr_raw)
        parsed_wr = lifecycle_common.parse_any_card(wr_path, wr_raw)
        self.assertIsNotNone(parsed_wr)
        assert parsed_wr is not None
        self.assertEqual(parsed_wr["type"], "weekly_review")
        self.assertEqual(parsed_wr.get("closed_at"), "2026-10-12T10:00:00+00:00")
        self.assertEqual(parsed_wr.get("timezone"), "UTC")

        series = reports_api.create_series(
            self.root, title="Еженедельный статус", template_id="project-status",
            cadence="weekly", start="2026-10-05",
        )
        series_path = self.root / series["path"]
        parsed_series = lifecycle_common.parse_any_card(series_path, series_path.read_bytes())
        self.assertIsNotNone(parsed_series)
        assert parsed_series is not None
        self.assertEqual(parsed_series["type"], "report_series")

        tpl = reports_api.save_template(
            self.root, title="Шаблон обзора",
            body="## Итоги\n", audience="team", guidance="Кратко.",
        )
        tpl_path = self.root / tpl["path"]
        parsed_tpl = lifecycle_common.parse_any_card(tpl_path, tpl_path.read_bytes())
        self.assertIsNotNone(parsed_tpl)
        assert parsed_tpl is not None
        self.assertEqual(parsed_tpl["type"], "report_template")

        for protected_rec in (parsed_wr, parsed_series, parsed_tpl):
            with self.assertRaises(ValueError):
                archive_delete.archive_record(self.root, protected_rec["id"], protected_rec["revision"])
            with self.assertRaises(ValueError):
                archive_delete.delete_record(self.root, protected_rec["id"], protected_rec["revision"])

    def test_p0_6_okr_sync_filename_rewrites_all_state_domains(self) -> None:
        self.assertIs(ops_okr_helpers.rename_target, rename_move.rename_target)

        dir_rec = storage.read_record(storage.create(self.root, "direction", "Продукт"))
        proj_path = storage.create(self.root, "project", "Ядро", direction=dir_rec["id"])
        proj_rec = storage.read_record(proj_path)
        proj_rel = proj_path.relative_to(self.root).as_posix()

        plan_svc = planning_api.Planning(self.root)
        plan = plan_svc.create_plan("Q1 Черновик", status="draft")
        task = plan_svc.create_task_in_plan(plan["id"], "Подготовить миграцию", project=proj_rec["id"], due="2026-12-20")

        okr_svc = okr_api.KeyResults(self.root)
        obj = okr_svc.create_objective("Старое имя цели", plan_id=plan["id"], direction=dir_rec["id"])
        kr = okr_svc.create("Ключевой результат", objective_id=obj["id"])

        old_obj_path = lifecycle_common.locate_managed_card(self.root, obj["id"])[0]
        old_rel = old_obj_path.relative_to(self.root).as_posix()

        # Populate a clean Markdown link on the project card plus compact entries, briefHistory,
        # ganttEntries, person facts, task resolution & predecessors, KR contextProjects, and plan members/includedProjects.
        proj_body = (
            f"# Ядро\n\n## Коротко\nСвязано с [целью](../{old_rel}).\n"
            f"_Обновлено: 2026-10-10 · ИИ · Основание: [Цель](../{old_rel})_\n"
        )
        storage.update(self.root, proj_rec["id"], proj_body, proj_rec["revision"])
        footer_text = f"_Обновлено: 2026-10-10 · ИИ · Основание: [Цель](../{old_rel})_"
        state_store.write_domains(self.root, "project", proj_rec["id"], {
            "briefHistory": [{
                "updated": "2026-10-10",
                "actor": "ai",
                "before": {"text": "Старая сводка", "sources": [{"id": obj["id"], "path": old_rel, "line": 1, "quote": "Старое"}]},
            }],
            "entries": {
                "e-brief-1": {
                    "field": "brief",
                    "author": "ai",
                    "manual": False,
                    "updated": "2026-10-10",
                    "textSnapshot": f"Связано с [целью](../{old_rel}).",
                    "footer": footer_text,
                    "footerLinks": [old_rel],
                    "sources": [{"id": obj["id"], "path": old_rel, "line": 1, "quote": "Старое"}],
                },
            },
        })
        state_store.write_domains(self.root, "task", task["id"], {
            "resolution": {
                "status": "accepted_by_stakeholder",
                "date": "2026-10-11",
                "actor": "manual",
                "reason": "Согласовано",
                "source": {"id": obj["id"], "path": old_rel, "line": 1, "quote": "Старое"},
            },
            "predecessors": [{"id": obj["id"], "path": old_rel}],
            "ganttEntries": {
                "g-1": {
                    "field": "summary",
                    "footerLinks": [old_rel],
                    "sources": [{"id": obj["id"], "path": old_rel, "line": 1, "quote": "Старое"}],
                },
            },
        })
        state_store.write_domains(self.root, "key_result", kr["id"], {
            "contextProjects": [{"id": obj["id"], "path": old_rel}],
        })
        task_rel = lifecycle_common.locate_managed_card(self.root, task["id"])[0].relative_to(self.root).as_posix()
        state_store.write_domains(self.root, "plan", plan["id"], {
            "members": [{"id": task["id"], "path": task_rel}, {"id": obj["id"], "path": old_rel}],
            "includedProjects": [{"id": proj_rec["id"], "path": proj_rel}, {"id": obj["id"], "path": old_rel}],
        })
        state_store.write_domains(self.root, "person", "person-test-1", {
            "facts": {
                "f-1": {"sourcePath": old_rel, "footerLinks": [old_rel, proj_rel]},
            },
        })

        fresh_obj = okr_svc.objective(obj["id"])
        renamed = vault_api.okr_rename(
            self.root, obj["id"], title="Новое имя цели", kind="objective",
            revision=fresh_obj["revision"], sync_filename=True, actor="manual",
        )
        new_rel = renamed["to"]
        self.assertNotEqual(new_rel, old_rel)
        self.assertTrue((self.root / new_rel).is_file())
        self.assertFalse((self.root / old_rel).exists())

        proj_state = state_store.read_state(self.root, "project", proj_rec["id"])
        assert proj_state is not None
        self.assertEqual(proj_state["briefHistory"][0]["before"]["sources"][0]["path"], new_rel)
        self.assertEqual(proj_state["entries"]["e-brief-1"]["sources"][0]["path"], new_rel)
        self.assertEqual(proj_state["entries"]["e-brief-1"]["footerLinks"], [new_rel])
        self.assertIn(new_rel, unquote(proj_state["entries"]["e-brief-1"]["footer"]))

        task_state = state_store.read_state(self.root, "task", task["id"])
        assert task_state is not None
        self.assertEqual(task_state["resolution"]["source"]["path"], new_rel)
        self.assertEqual(task_state["predecessors"][0]["path"], new_rel)
        self.assertEqual(task_state["ganttEntries"]["g-1"]["footerLinks"], [new_rel])
        self.assertEqual(task_state["ganttEntries"]["g-1"]["sources"][0]["path"], new_rel)

        kr_state = state_store.read_state(self.root, "key_result", kr["id"])
        assert kr_state is not None
        self.assertEqual(kr_state["contextProjects"][0]["path"], new_rel)

        plan_state = state_store.read_state(self.root, "plan", plan["id"])
        assert plan_state is not None
        self.assertIn(new_rel, [m["path"] for m in plan_state["members"]])
        self.assertNotIn(old_rel, [m["path"] for m in plan_state["members"]])
        self.assertIn(new_rel, [p["path"] for p in plan_state["includedProjects"]])

        person_state = state_store.read_state(self.root, "person", "person-test-1")
        assert person_state is not None
        assert isinstance(person_state["facts"], dict)
        self.assertEqual(person_state["facts"]["f-1"]["sourcePath"], new_rel)
        self.assertEqual(person_state["facts"]["f-1"]["footerLinks"], sorted([new_rel, proj_rel]))

    def test_p0_7_mcp_as_of_dedup_and_default_web_port_8766(self) -> None:
        okr_extra = mcp_tools_planning_ext.okr_manage_extra_properties()
        self.assertNotIn("as_of", okr_extra)

        okr_schema = mcp_tools_planning.tool_okr_manage()
        self.assertIn("as_of", okr_schema["inputSchema"]["properties"])

        plan_gantt_schema = mcp_tools_planning.tool_plan_gantt()
        self.assertIn("as_of", plan_gantt_schema["inputSchema"]["properties"])

        self.assertEqual(webserver.DEFAULT_WEB_PORT, 8766)
        self.assertEqual(inspect.signature(webserver.server).parameters["port"].default, 8766)
        self.assertEqual(inspect.signature(webserver.serve).parameters["port"].default, 8766)

        parser = cli_runner.command_line()
        parsed = parser.parse_args(["--vault", str(self.root), "work"])
        self.assertEqual(parsed.port, webserver.DEFAULT_WEB_PORT)


if __name__ == "__main__":
    unittest.main()
