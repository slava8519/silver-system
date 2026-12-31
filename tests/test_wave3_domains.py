"""Regression and contract tests for Wave 3 domain deduplication."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from second_brain.core import api as core_api
from second_brain.core import storage
from second_brain.inbox import api as inbox_api
from second_brain.inbox import arrival_view, inbox_core, routing
from second_brain.okr import api as okr_api
from second_brain.people import api as people_api
from second_brain.people import index_api, team_links
from second_brain.planning import api as planning_api
from second_brain.planning import plan_carryover, task_history
from second_brain.projects import api as projects_api
from second_brain.projects import card_api
from second_brain.reports import report_sources, weekly_report
from second_brain.work import api as work_api


REPO_ROOT = Path(__file__).resolve().parent.parent


class Wave3DomainsTests(unittest.TestCase):
    def test_tx_builders_and_guards_migrated_to_core_api(self) -> None:
        migrated = (
            "second_brain/okr/okr_criteria_events.py",
            "second_brain/okr/okr_editing.py",
            "second_brain/planning/gantt_outcomes.py",
            "second_brain/planning/plan_carryover.py",
            "second_brain/planning/edit_preview.py",
            "second_brain/planning/plan_lifecycle.py",
            "second_brain/projects/cascade_close.py",
            "second_brain/planning/cycles.py",
        )
        forbidden = (
            "def _tx_entry(",
            "def _tx_guards(",
            "def _file_guards(",
            "def _scope_tx_entry(",
            "def _scope_tx_guards(",
            "def _tx_change_metadata(",
            "def tx_entry(",
            "def tx_guards(",
        )
        for rel in migrated:
            text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            for marker in forbidden:
                self.assertNotIn(marker, text, f"{rel} still defines {marker}")

    def test_work_and_okr_canonical_constants_and_decimal_format(self) -> None:
        self.assertEqual(work_api.WORK_CARD_FOLDERS, {"task": "Tasks", "plan": "Plans"})
        self.assertEqual(work_api.KR_KINDS, {"key_result": "Plans/OKR"})
        self.assertEqual(work_api.OBJECTIVE_KINDS, {"objective": "Plans/OKR/Objectives"})
        self.assertEqual(work_api.TASK_DATE_FIELDS, ("due", "forecast", "completed"))
        self.assertEqual(planning_api.TASK_DATE_FIELDS, work_api.TASK_DATE_FIELDS)
        self.assertEqual(planning_api.TASK_DATE_LABELS, work_api.TASK_DATE_LABELS)
        self.assertEqual(work_api.LINKED_TASKS_HEADING, "## Связанные работы")
        self.assertEqual(work_api.CYCLE_HEADING, "## Итог цикла")
        self.assertEqual(work_api.TASK_ID_MARKER, "<!-- task-id:")

        self.assertEqual(okr_api.CANONICAL_KR_KINDS, ("deadline", "monthly_metric", "quarterly_metric"))
        self.assertEqual(okr_api.KR_OUTCOME_MODES, ("deadline", "monthly_metric", "quarterly_metric", "metric"))
        self.assertEqual(okr_api.CRITERION_PERIODS, ("point", "month", "quarter", "test", "check"))
        self.assertEqual(
            okr_api.CRITERION_HISTORY_KEYS,
            ("history", "baselineHistory", "resolutionHistory", "targetHistory"),
        )
        self.assertEqual(okr_api.OPERATOR_SYMBOLS, {"<=": "≤", ">=": "≥", "=": "="})
        self.assertEqual(okr_api.RESOLUTION_STATUSES, ("measured", "accepted_by_stakeholder", "cancelled"))
        self.assertEqual(
            okr_api.PROPOSAL_FIELDS,
            frozenset({"proposedMonth", "proposalActor", "proposalReason", "proposalSources"}),
        )
        self.assertEqual(okr_api.format_plain_decimal(Decimal("0")), "0")
        self.assertEqual(okr_api.format_plain_decimal(Decimal("-0.00")), "0")
        self.assertEqual(okr_api.format_plain_decimal(Decimal("1.000")), "1")
        self.assertEqual(okr_api.format_plain_decimal(Decimal("0.2500")), "0.25")
        self.assertEqual(okr_api.format_plain_decimal(Decimal("12.345")), "12.345")

    def test_render_kr_card_and_state_stages_and_avoids_path_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage.initialize(root)
            dir_path = root / "Directions" / "d1.md"
            dir_path.write_text("---\ntype: direction\nid: d1\ntitle: Direction One\nschema_version: 1\n---\n", encoding="utf-8")
            obj_path = root / "Plans" / "OKR" / "Objectives" / "o1.md"
            obj_path.parent.mkdir(parents=True, exist_ok=True)
            obj_path.write_text("---\ntype: objective\nid: o1\ntitle: Objective One\nschema_version: 1\n---\n", encoding="utf-8")
            used_paths: set[Path] = set()
            fields = {
                "type": "key_result",
                "schema_version": 1,
                "id": "kr-1",
                "title": "Deliver API",
                "objective_id": "o1",
                "objective": "Objective One",
                "direction": "d1",
            }
            first = okr_api.render_kr_card_and_state(
                root,
                fields=fields,
                area_title="Direction One",
                dir_path=dir_path,
                parent_title="Objective One",
                parent_path=obj_path,
                context_projects=[{"id": "p1", "title": "Project One", "path": "Projects/p1.md"}],
                tasks=[{"id": "t1", "title": "Task One", "path": "Tasks/t1.md"}],
                weight="0.5",
                weight_objective_id="o1",
                now_iso="2026-06-01T10:00:00+00:00",
                used_paths=used_paths,
            )
            self.assertIn("## Контекстные проекты", first["body"])
            self.assertIn(work_api.LINKED_TASKS_HEADING, first["body"])
            self.assertEqual(first["kr_state"]["members"], [{"id": "t1", "path": "Tasks/t1.md"}])
            self.assertEqual(first["kr_state"]["contextProjects"], [{"id": "p1", "path": "Projects/p1.md"}])
            self.assertEqual(len(first["tx_ops"]), 2)
            self.assertEqual(len(first["entries"]), 2)
            second = okr_api.render_kr_card_and_state(
                root,
                fields={**fields, "id": "kr-2"},
                area_title="Direction One",
                dir_path=dir_path,
                used_paths=used_paths,
            )
            self.assertNotEqual(first["kr_path"], second["kr_path"])
            self.assertTrue(second["kr_path"].stem.endswith("-2"))

            unstaged = okr_api.render_kr_card_and_state(
                root, fields=fields, area_title="Direction One", dir_path=dir_path, stage=False,
            )
            self.assertEqual(set(unstaged.keys()), {"body", "kr_state"})

    def test_inbox_markers_keys_matching_and_chunk_validation(self) -> None:
        self.assertEqual(inbox_api.FIELD_LABELS, {"status": "Статус", "due": "Срок", "next_step": "Следующий шаг"})
        self.assertEqual(inbox_api.STREAM_EVENT_ACTIONS, ("project_event", "direction_event", "direction_desk"))
        self.assertEqual(inbox_api.INBOX_EVENT_MARKER_PREFIX, "# inbox-event ")
        self.assertEqual(inbox_api.INBOX_CHANGE_MARKER_PREFIX, "# inbox-change ")
        self.assertIs(inbox_core.KINDS, people_api.FACT_KINDS)
        self.assertIs(routing._UNSET, core_api.UNSET)
        self.assertIs(arrival_view._size, core_api.json_utf8_bytes)
        self.assertIs(task_history._size, core_api.json_utf8_bytes)

        self.assertEqual(
            inbox_api.parse_receipt_link_marker("<!-- person-id: alice%20smith -->"),
            ("person", "alice smith"),
        )
        self.assertEqual(
            inbox_api.parse_receipt_link_marker("<!-- fact-id: fact%2F42 -->"),
            ("fact", "fact/42"),
        )
        self.assertIsNone(inbox_api.parse_receipt_link_marker("<!-- other-id: x -->"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage.initialize(root)
            raw = b"<!-- person-id: p%20one -->\n<!-- fact-id: f%20two -->\n"
            participants, facts = inbox_core.receipt_participants_and_facts(root, raw, "a" * 64)
            self.assertEqual(participants, {"p one"})
            self.assertEqual(facts, {"f two"})

        k1 = inbox_api.project_event_key("a" * 64, 3, "quote", "p1")
        k2 = inbox_api.project_event_key("a" * 64, 3, "quote", "p1", fact_key="k")
        k3 = inbox_api.project_event_key("a" * 64, 3, "quote", "d1", kind="direction_desk")
        self.assertTrue(all(core_api.is_hex64(k) for k in (k1, k2, k3)))
        self.assertEqual(len({k1, k2, k3}), 3)

        c_proj = inbox_api.field_change_key("a" * 64, 2, "d1", "p1", "status", target_kind="project")
        c_dir = inbox_api.field_change_key("a" * 64, 2, "d1", "d1", "next_step", target_kind="direction")
        self.assertTrue(core_api.is_hex64(c_proj) and core_api.is_hex64(c_dir))
        self.assertNotEqual(c_proj, c_dir)

        card_row = {"text": "Ship", "sources": [{"id": "a" * 64, "line": 4, "quote": "Ship now"}]}
        self.assertTrue(inbox_api.match_stream_event(card_row, source_id="a" * 64, line=4, quote="Ship now", text="Ship"))
        self.assertFalse(inbox_api.match_stream_event(card_row, source_id="a" * 64, line=4, quote="Ship now", text="Other"))
        cand_row = {"text": "Ship", "source": {"id": "a" * 64, "line": 4, "quote": "Ship now"}}
        self.assertTrue(inbox_api.match_stream_event(cand_row, source_id="a" * 64, line=4, quote="Ship now", text="Ship"))

        self.assertEqual(
            inbox_api.validate_chunk_window_args(
                window_size=20, overlap=2, start_line=1, include_krs=True,
                max_chars=inbox_api.MIN_INBOX_BUDGET, include_catalog="auto",
            ),
            "auto",
        )
        with self.assertRaises(ValueError):
            inbox_api.validate_chunk_window_args(
                window_size=20, overlap=2, start_line=1, include_krs=True,
                max_chars=inbox_api.MIN_INBOX_BUDGET - 1, include_catalog="auto",
            )
        with self.assertRaises(ValueError):
            inbox_api.validate_chunk_window_args(
                window_size=20, overlap=2, start_line=1, include_krs=True,
                max_chars=inbox_api.MAX_INBOX_BUDGET + 1, include_catalog="auto",
            )

    def test_review_tokens_section_window_project_keys_and_carryover_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storage.initialize(root)
            self.assertIsNone(work_api.read_review_token(root, "PlanProjects", "abc"))
            work_api.write_review_token(root, "PlanProjects", "abc", "tok-123")
            self.assertEqual(work_api.read_review_token(root, "PlanProjects", "abc"), "tok-123")
            self.assertTrue(work_api.review_token_path(root, "PlanProjects", "abc").is_file())

        self.assertEqual(projects_api.PROJECT_STATE_KEYS, ("status", "projectStart", "due", "nextStep"))
        self.assertEqual(card_api.PROJECT_STATE_KEYS, projects_api.PROJECT_STATE_KEYS)
        self.assertTrue(callable(planning_api.commit_gantt_entry_edit))
        self.assertTrue(callable(planning_api.enrich_gantt_task_row))

        lines = ["intro\n", "## Коротко\n", "line 1\n", "## Другой\n", "line 2\n"]
        self.assertEqual(work_api.section_window(lines, "brief", set(), base=10), (2, 3))
        dup_lines = ["## Коротко\n", "a\n", "## Коротко\n", "b\n"]
        with self.assertRaises(storage.ConflictError) as ctx:
            work_api.section_window(dup_lines, "brief", set(), base=10)
        self.assertIn("12", str(ctx.exception))

        for raw_status in ("cancelled", "canceled", "отмена", "отменено", "отменен", "отменена"):
            skip = plan_carryover._classify_task_skip(
                {"id": "t1", "status": raw_status},
                archived_ids=set(),
                live_exists=True,
                exclude_statuses=("cancelled",),
            )
            self.assertEqual(skip, "cancelled", raw_status)

    def test_people_edit_fields_and_reports_contracts(self) -> None:
        self.assertEqual(
            people_api.PERSON_EDIT_FIELDS,
            ("role", "focus", "contacts", "manager", "status", "aliases", "external_id", "name"),
        )
        self.assertEqual(
            people_api.TEAM_EDIT_FIELDS,
            ("parent", "leads", "group_kind", "summary", "status", "aliases", "external_id", "name"),
        )
        self.assertEqual(index_api._PARENT_LABEL, team_links.PARENT_HEADING.removeprefix("## "))
        self.assertEqual(index_api._LEADS_LABEL, team_links.LEADS_HEADING.removeprefix("## "))
        self.assertEqual(index_api._ROSTER_LABEL, team_links.ROSTER_HEADING.removeprefix("## "))

        valid_saved = {
            "path": f"Sources/Originals/{'a' * 64}.md",
            "line": 1,
            "ref": "b" * 64,
            "quote": "Confirmed fact",
            "sourceDigest": "c" * 64,
            "sectionRef": "d" * 64,
        }
        report_sources.validate_saved(valid_saved)
        with self.assertRaises(ValueError):
            report_sources.validate_saved({**valid_saved, "ref": "not-hex"})
        with self.assertRaises(ValueError):
            report_sources.validate_saved({**valid_saved, "sourceDigest": "A" * 64})
        self.assertIs(weekly_report.TASK_DATE_LABELS, planning_api.TASK_DATE_LABELS)
        self.assertIs(weekly_report.sha256_bytes, core_api.sha256_bytes)


if __name__ == "__main__":
    unittest.main()
