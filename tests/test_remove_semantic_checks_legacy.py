"""Extended acceptance suite for Scenarios 6, 8, and 9 (legacy vault & cross-channel guards)."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import api as core
from second_brain.inbox.api import Batch, Capture, Inbox, Routing
from second_brain.interfaces.mcp.mcp_server import SecondBrainMCPServer
from second_brain.interfaces.web.intake_web import intake_or_people_route
from second_brain.interfaces.web.okr_web import write as okr_web_write
from second_brain.interfaces.web.workspace_web import get_workspace_route
from second_brain.okr.api import KeyResults, Progress
from second_brain.people.api import People, fact_id, insert_fact_into_section, format_clean_fact_block, parse_facts
from second_brain.planning.api import Gantt, OffplanGantt, Planning, read_gantt_entries
from second_brain.projects.api import ProjectActivity, direction_overview, parse_layout
from second_brain.vault.api import Workspace, check_vault, history_operation, refresh_all

if __package__:
    from .cli_test_helpers import run_cli, run_cli_json
    from .helpers.legacy_vault import build_legacy_vault
    from .test_remove_semantic_checks_acceptance import _proj_rev, _rule_rev, _seed_three_directions, _write_card
else:
    from cli_test_helpers import run_cli, run_cli_json
    from helpers.legacy_vault import build_legacy_vault
    from test_remove_semantic_checks_acceptance import _proj_rev, _rule_rev, _seed_three_directions, _write_card


class RemoveSemanticChecksLegacyAndGuardsTests(unittest.TestCase):
    def test_scenario_6_literal_statuses_questions_commonmark_and_privacy(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            _seed_three_directions(root)
            note_id = "note-q"
            _write_card(
                root / "Notes" / "Проба.md",
                {"type": "note", "schema_version": 1, "id": note_id, "title": "Проба", "direction": "dir-it"},
                "# Проба\nРешили попробовать\n### Вопрос\nПроверить ли перенос?\n",
            )
            proj_path = root / "Projects" / "Этапный.md"
            _write_card(
                proj_path,
                {"type": "project", "schema_version": 1, "id": "proj-stage", "title": "Этапный", "direction": "dir-it", "status": "Закрыт только первый этап"},
                "# Этапный\n\n## Коротко\n\nРиски сняты\n\n## Последнее\n\n- Проверить ли перенос?\n  [Проба · 4](../Notes/Проба.md)\n",
            )
            _write_card(
                root / "Tasks" / "Ручная.md",
                {"type": "task", "schema_version": 1, "id": "task-manual-status", "title": "Ручная", "direction": "dir-it", "project": "proj-stage", "status": "завершено вручную в комментарии"},
                "# Ручная\n",
            )
            act = ProjectActivity(root).catalog()
            stage_proj = next(p for p in act["projects"] if p["id"] == "proj-stage")
            self.assertEqual(stage_proj["statusGroup"], "unknown")
            ov = direction_overview(root, limit=10, direction="dir-it")["items"][0]
            self.assertTrue(any("Проверить ли перенос?" in (ev or {}).get("text", "") for ev in [ov.get("latest"), *ov.get("sameDay", [])]))
            offplan = OffplanGantt(root).view(direction="dir-it", include_standalone=True, include_completed=False)
            self.assertTrue(any(row["id"] == "task-manual-status" for row in offplan["items"]))

            # Unlinked similar phrases ("согласовали" vs "не согласовали") in clean CommonMark stay distinct (no similarity transfer)
            cap = Capture(root).save_text("Мы согласовали план 2026-10-18\nМы не согласовали план 2026-10-19", "Согласование")
            p = next(r for r in Batch(root).pending() if r["path"] == cap["path"])
            Batch(root).apply({
                "path": cap["path"], "revision": p["revision"],
                "actions": [
                    {"line": 1, "quote": "Мы согласовали план 2026-10-18", "kind": "project_event", "direction": "dir-it",
                     "project": "proj-it", "rule_revision": _rule_rev(root, "dir-it"),
                     "expected_revision": _proj_rev(root, "proj-it"),
                     "summary": "Мы согласовали план", "date": "2026-10-18"},
                    {"line": 2, "quote": "Мы не согласовали план 2026-10-19", "kind": "project_event", "direction": "dir-it",
                     "project": "proj-it", "rule_revision": _rule_rev(root, "dir-it"),
                     "expected_revision": _proj_rev(root, "proj-it"),
                     "summary": "Мы не согласовали план", "date": "2026-10-19",
                     "targets": [{"kind": "task", "id": "task-it", "revision": Planning(root).task("task-it")["revision"], "summary": "Мы не согласовали план"}]},
                ],
            })
            proj_rec = core.read_record(root / "Projects" / "Миграция Postgres.md", include_raw=True)
            _, entries_p, _ = parse_layout(proj_rec, root=root)
            self.assertEqual(len([e for e, _, _ in entries_p if e["field"] == "event"]), 2)
            task_rec = Planning(root).find("task", "task-it")[2]
            task_entries = read_gantt_entries(task_rec["body"].splitlines(keepends=True), "latest", record=task_rec, root=root)
            self.assertEqual(len(task_entries), 1)
            # Adding an unlinked CommonMark paragraph "не согласовали" must NOT inherit metadata from "согласовали"
            clean_task_body = "## Последнее\n\nМы не согласовали план\n"
            t_rec2 = {**task_rec, "body": clean_task_body, "body_start": 5}
            clean_entries = read_gantt_entries(clean_task_body.splitlines(keepends=True), "latest", record=t_rec2, root=root)
            self.assertFalse(clean_entries[0][0]["sources"])

            # people_facts: shared -> personal allowed (downgraded), personal -> shared blocked (fail-closed)
            pid = "person-anna"
            p_path = root / "People" / "Анна Петрова.md"
            _write_card(p_path, {"type": "person", "schema_version": 1, "id": pid, "title": "Анна Петрова"}, "# Анна Петрова\n")
            src_info = {"id": "src-s", "path": "Notes/Проба.md", "line": 2, "quote": "Решили попробовать"}
            f_shared = {"kind": "fact", "direction": "dir-it", "visibility": "shared", "sourceId": "src-s",
                        "sourcePath": "Notes/Проба.md", "line": 2, "quote": "Решили попробовать"}
            f_pers = {"kind": "observation", "direction": "dir-it", "visibility": "personal", "sourceId": "src-p",
                      "sourcePath": "Notes/Проба.md", "line": 4, "quote": "Проверить ли перенос?"}
            fid_s = fact_id(pid, "src-s", f_shared)
            fid_p = fact_id(pid, "src-p", f_pers)
            from second_brain.core import state_store
            t_s, b_s, a_s = state_store.prepare_domains(root, "person", pid, {"facts": {
                fid_s: {"id": fid_s, **f_shared, "versions": []},
                fid_p: {"id": fid_p, **f_pers, "versions": []},
            }})
            t_s.parent.mkdir(parents=True, exist_ok=True)
            core.replace_bytes(t_s, b_s, a_s)
            # Write card placing f_shared inside ## Личные наблюдения (downgrade) and f_pers inside ## Общие факты (blocked!)
            rec_p, _ = core.parse_record(p_path, p_path.read_bytes(), kinds=("person",))
            body = insert_fact_into_section("", "personal", format_clean_fact_block("Факт", "ИТ", "Решили попробовать", "[Проба, строка 2](../Notes/Проба.md)"), "\n")
            body = insert_fact_into_section(body, "shared", format_clean_fact_block("Наблюдение", "ИТ", "Проверить ли перенос?", "[Проба, строка 4](../Notes/Проба.md)"), "\n")
            p_path.write_bytes(core.patch_header(p_path.read_bytes(), rec_p, {}) + body.encode("utf-8"))
            parsed = parse_facts(core.parse_record(p_path, p_path.read_bytes(), kinds=("person",))[0], root=root)
            self.assertIn(fid_s, parsed)
            self.assertEqual(parsed[fid_s]["visibility"], "personal")
            self.assertNotIn(fid_p, parsed)

    def test_scenario_8_tamper_resistance_and_reason_codes_across_cli_mcp_web(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ids = _seed_three_directions(root)
            secret = "ЛИЧНЫЙ_СЕКРЕТ_999"
            cap = Capture(root).save_text(f"Нормальная строка 2026-10-20\n{secret} 2026-10-20", "Проверка")
            pending = next(r for r in Batch(root).pending() if r["path"] == cap["path"])
            rev = pending["revision"]
            t_rev = Planning(root).task("task-it")["revision"]
            kr_rev = KeyResults(root).show(ids["kr"])["revision"]

            # 1. Tamper quote -> invalid_quote; invalid value -> invalid_value; source_restricted -> masks private text
            proj_rev = _proj_rev(root, "proj-it")
            r_it = _rule_rev(root, "dir-it")
            res = Batch(root).apply({
                "path": cap["path"], "revision": rev,
                "actions": [
                    {"line": 1, "quote": "ПОДДЕЛЬНАЯ ЦИТАТА", "kind": "project_event", "direction": "dir-it",
                     "project": "proj-it", "rule_revision": r_it, "expected_revision": proj_rev,
                     "summary": "Событие", "date": "2026-10-20"},
                    {"line": 2, "quote": f"{secret} 2026-10-20", "kind": "project_event", "direction": "dir-it",
                     "project": "proj-it", "rule_revision": r_it, "expected_revision": proj_rev,
                     "summary": "Утечка", "date": "2026-10-20", "personal": True},
                ],
            })
            codes = {row["reasonCode"] for row in res["triage"]}
            self.assertEqual(codes, {"invalid_quote", "source_restricted"})
            self.assertNotIn(secret, json.dumps(res, ensure_ascii=False))

            # 2. Invalid readiness value 101% across CLI / MCP / Web -> typed error, state unchanged
            cli_err = run_cli(root, "task-readiness", "task-it", "--value", "101", "--date", "2026-10-20", "--kind", "estimate", "--revision", t_rev, "--reason", "test", "--actor", "manual", "--owner-confirmed")
            self.assertNotEqual(cli_err.returncode, 0)
            with self.assertRaises(ValueError):
                res = SecondBrainMCPServer(root).call_tool("task_manage", {
                    "action": "readiness", "id": "task-it", "value": "101", "date": "2026-10-20",
                    "kind": "estimate", "revision": t_rev, "reason": "test", "owner_confirmed": True,
                })
                if res.get("isError"):
                    raise ValueError(res["content"][0]["text"])
            with self.assertRaises(ValueError):
                okr_web_write(root, "readiness", {
                    "id": "task-it", "value": "101", "date": "2026-10-20", "kind": "estimate",
                    "revision": t_rev, "reason": "test", "resultId": ids["kr"], "expectedPlanId": ids["plan"],
                })
            # 3. Stale revision & wrong unit & disallowed field permission via Rule
            with self.assertRaises(core.ConflictError):
                Progress(root).set_readiness("task-it", value=50, date="2026-10-20", kind="estimate", revision="0" * 64, actor="manual", owner_confirmed=True, reason="stale")
            with self.assertRaises(ValueError):
                KeyResults(root).measure(ids["kr"], value="abc", date="2026-10-20", source={"path": cap["path"], "line": 1, "quote": f"Нормальная строка 2026-10-20"}, revision=kr_rev)
            # Restrict project_fields to ["event"] only -> status write rejected with rule_conflict
            r_it_rule = next(r for r in Routing(root).rules() if r["direction"] == "dir-it")
            Routing(root).save_rule({
                "direction": "dir-it", "instructions": r_it_rule["instructions"],
                "project_fields": ["event"], "expected_revision": r_it_rule["revision"],
            })
            cap2 = Capture(root).save_text("Статус: В работе", "Статус")
            p2 = next(r for r in Batch(root).pending() if r["path"] == cap2["path"])
            b2 = Batch(root).apply({
                "path": cap2["path"], "revision": p2["revision"],
                "actions": [{"line": 1, "quote": "Статус: В работе", "kind": "project", "field": "status", "direction": "dir-it",
                             "project": "proj-it", "rule_revision": _rule_rev(root, "dir-it"), "expected_revision": proj_rev, "value": "В работе"}],
            })
            self.assertEqual(b2["triage"][0]["reasonCode"], "rule_conflict")
            self.assertIsNone(core.read_record(root / "Projects" / "Миграция Postgres.md").get("status"))

    def test_scenario_9_legacy_vault_parity_check_recovery_and_refresh(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            legacy = build_legacy_vault(root)

            # 1. Read parity across CLI, MCP, Web (all 3 directions + OKR + Inbox triage)
            mcp = SecondBrainMCPServer(root)
            cli_ov = run_cli_json(root, "overview")
            mcp_ov = mcp.call_tool("vault_overview", {"mode": "brief"})["structuredContent"]
            _, web_ov = get_workspace_route(Workspace(root), "/api/direction-states", {}, language="ru")
            cli_dir = run_cli_json(root, "list", "--type", "direction")
            self.assertEqual(cli_ov["name"], root.name)
            self.assertEqual({d["id"] for d in cli_dir["items"]}, set(legacy["directions"].values()))
            self.assertEqual(mcp_ov["counts"]["direction"], 3)
            self.assertEqual({d["id"] for d in web_ov["items"]}, set(legacy["directions"].values()))

            cli_triage = run_cli_json(root, "inbox-triage")
            mcp_triage = mcp.call_tool("inbox_read", {"action": "triage"})["structuredContent"]
            _, web_triage, _, _ = intake_or_people_route(root, People(root), "/api/inbox/triage", {}, request_path="/api/inbox/triage", language="ru")
            self.assertEqual(len(cli_triage["items"]), len(mcp_triage["items"]))
            self.assertEqual(len(web_triage["items"]), len(cli_triage["items"]))
            self.assertEqual(
                {t["triageKind"] for t in cli_triage["items"]},
                {"technical", "owner_question"},
            )
            self.assertEqual(Progress(root).readiness(legacy["tasks"]["active"])["readiness"]["value"], "55")
            self.assertEqual(Progress(root).readiness(legacy["tasks"]["freeform_partial"])["readiness"]["value"], "40")

            # 2. check_vault -> zero on-read failures or reopened questions
            checked = check_vault(root)
            self.assertEqual(checked["issues"]["items"], [])

            # 3. history_recovery preview -> apply -> undo distinguishing kind == "triage" vs != "triage"
            open_src = legacy["receipt_open_triage"]
            tech_step_id = open_src["technical_id"]
            owner_step_id = open_src["owner_id"]
            state_file = root / "Settings/State/receipts" / f"{open_src['source_id']}.json"
            state_before = state_file.read_bytes() if state_file.exists() else None
            # Attempt to reclassify explicit owner_question (orig_action["kind"] == "triage") -> rejected in preview
            bad_preview = history_operation(root, {"action": "history_preview", "actions": [
                {"kind": "triage", "source_id": open_src["source_id"], "id": owner_step_id, "mode": "reclassify", "triage_kind": "technical", "reason": "Нельзя"},
            ]})
            self.assertFalse(bad_preview["applicable"])

            actions = [
                {"kind": "triage", "source_id": open_src["source_id"], "id": tech_step_id, "mode": "reclassify", "reason": "Уточнение кода ошибки"},
                {"kind": "clarification", "id": legacy["receipt_corrected"]["question_id"], "clarification_revision": legacy["receipt_corrected"]["clarification_revision"], "reason": "Уточнение авторства ответа"},
            ]
            preview = history_operation(root, {"action": "history_preview", "actions": actions})
            self.assertTrue(preview["applicable"])
            self.assertEqual(preview["items"][0]["kind"], "triage")
            self.assertEqual(preview["items"][1]["kind"], "clarification")

            req_id = "legacy-rec-1"
            applied = history_operation(root, {"action": "history_apply", "request_id": req_id, "revision": preview["revision"], "actions": actions})
            triage_after = {row["id"]: row for row in Batch(root).triage()}
            self.assertEqual(triage_after[tech_step_id]["rootTriageId"], tech_step_id)
            self.assertEqual(triage_after[owner_step_id]["triageKind"], "owner_question")

            undone = history_operation(root, {"action": "history_undo", "request_id": req_id, "revision": applied["revision"]})
            self.assertEqual(undone["status"], "undone")
            self.assertEqual(state_file.read_bytes() if state_file.exists() else None, state_before)

            # 4. refresh_all -> preserves legacy IDs, authors, sources, decisions, zero reopened questions
            refreshed = refresh_all(root)
            self.assertEqual(refreshed["issues"]["items"], [])
            proj_after = core.read_record(core.find_record(root, legacy["projects"]["legacy_active"]))
            self.assertEqual(proj_after["id"], legacy["projects"]["legacy_active"])
            kr_md_after = KeyResults(root).show(legacy["kr_md_id"])
            self.assertEqual(kr_md_after["criteria"][0]["measurement"]["value"], "80")
            self.assertIs(kr_md_after["criteria"][1]["measurement"]["value"], True)
            self.assertEqual(KeyResults(root).show(legacy["kr_state_id"])["measurement"]["value"], "40")

    def test_legacy_receipt_retry_replay_preserves_pre_spec_text_and_null_summary_changes(self) -> None:
        from second_brain.inbox import inbox_core

        digest = "a" * 64
        qid = inbox_core.question_id(digest, "initial", 0)
        orig_action = {
            "kind": "project_event",
            "direction": "dir-1",
            "project": "proj-1",
            "line": 12,
            "quote": "x" * 650,
            "expected_revision": "r1",
            "rule_revision": "rr1",
            "text": "Первая формулировка события",
        }
        retried_action = {
            **orig_action,
            "quote": "x" * 200,
            "expected_revision": "r2",
            "text": "Уточнённая формулировка события",
            "summary": None,
        }
        legacy_step = {
            "kind": "triage",
            "id": qid,
            "path": "Inbox/demo.txt",
            "source_path": f"Sources/Originals/{digest}.txt",
            "revision": digest,
            "line": 12,
            "quote": orig_action["quote"],
            "reason": "Укажите точную цитату из выбранной строки (до 600 символов).",
            "reasonCode": "invalid_quote",
            "retryable": True,
            "status": "open",
        }
        base_events = [
            {"op": "begin", "job": "initial", "path": "Inbox/demo.txt",
             "source_path": f"Sources/Originals/{digest}.txt", "actions": [orig_action]},
            {"op": "step", "job": "initial", "index": 0, "result": legacy_step},
            {"op": "end", "job": "initial"},
        ]
        retry_begin = {
            "op": "begin", "job": qid, "actor": "ai", "retry": "invalid_quote",
            "path": "Inbox/demo.txt", "source_path": f"Sources/Originals/{digest}.txt",
            "actions": [retried_action],
        }
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state_dir = root / "Settings/State/receipts"
            state_dir.mkdir(parents=True)
            state_file = state_dir / f"{digest}.json"

            def write_events(events: list[dict[str, object]]) -> None:
                state_file.write_text(
                    json.dumps({"schema_version": 1, "kind": "receipt", "id": digest, "events": events}, ensure_ascii=False),
                    encoding="utf-8",
                )

            # 1. Legacy receipt (without triageKind) replays cleanly on read.
            write_events([*base_events, retry_begin])
            jobs, questions = inbox_core.read_journal(b"", digest, root=root)
            self.assertIn(qid, jobs)
            self.assertEqual(questions[qid]["reasonCode"], "invalid_quote")

            # 2. Live retry (replay=False) still enforces strict editable-field whitelist.
            write_events(base_events)
            jobs_before, questions_before = inbox_core.read_journal(b"", digest, root=root)
            with self.assertRaises(ValueError):
                inbox_core.retry_target(jobs_before, questions_before[qid], [retried_action])

            # 3. Post-spec receipt (with triageKind) still enforces strict editable-field whitelist on replay.
            modern_events = [
                base_events[0],
                {"op": "step", "job": "initial", "index": 0, "result": {**legacy_step, "triageKind": "technical"}},
                base_events[2],
                retry_begin,
            ]
            write_events(modern_events)
            with self.assertRaises(core.ConflictError):
                inbox_core.read_journal(b"", digest, root=root)


if __name__ == "__main__":
    unittest.main()
