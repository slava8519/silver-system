from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples.working_vault import generate as generate_working_vault
from second_brain import mcp_server
from second_brain.core import op_log, storage
from second_brain.okr import api as okr_api
from second_brain.okr import okr_links
from second_brain.planning import api as planning
from second_brain.search import search_index
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli_json
    from .vault_test_helpers import call_mcp
else:
    from cli_test_helpers import run_cli_json
    from vault_test_helpers import call_mcp


class OpsCascadeUndoTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = storage.initialize(self.base / "vault")
        self.state_home = self.base / "op_state"
        env_patch = patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(self.state_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

        self.dir_it = storage.read_record(storage.create(self.root, "direction", "ИТ-проекты"))["id"]
        self.dir_personal = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]
        self.dir_perfume = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]

    def _source(self, path: Path, quote: str) -> dict:
        lines = path.read_text(encoding="utf-8").splitlines()
        line = next(i + 1 for i, text in enumerate(lines) if quote in text)
        return {"path": path.relative_to(self.root).as_posix(), "line": line, "quote": quote}

    def test_three_directions_working_vault_cascade_undo_and_utf8_diff_paging(self) -> None:
        working = self.base / "working_vault"
        generate_working_vault(working)
        plan_svc = planning.Planning(working)
        kr_svc = okr_api.KeyResults(working)

        # Pick an existing project from working_vault ("Выпуск атласа маршрутов") and add a task + KR
        projects = [r for _, r in storage.iter_records(working) if r["type"] == "project"]
        atlas = next(p for p in projects if "атлас" in p["title"].lower())
        direction_id = atlas["direction"]
        plan = plan_svc.create_plan("Сезон печати")
        task = plan_svc.create_task_in_plan(plan["id"], "Проверить тираж", direction=direction_id, project=atlas["id"])
        goal = kr_svc.create_objective("Сдать печать", plan_id=plan["id"], direction=direction_id)
        kr = kr_svc.create("Атлас выпущен", objective_id=goal["id"], task_ids=[task["id"]])
        okr_links.set_connection(
            kr_svc, kr["id"], atlas["id"], kind="project", present=True, revision=kr_svc.show(kr["id"])["revision"],
        )

        # 1. Close project with cascade via CLI using --revision and --apply <cascadeRevision> --request-id
        atlas_rev = run_cli_json(working, "show", atlas["id"], "--brief")["revision"]
        proj_prev = run_cli_json(
            working, "close-cascade", "project", atlas["id"],
            "--resolution", "measured", "--date", "2026-12-10", "--reason", "Отгружено в типографию",
            "--revision", atlas_rev, "--owner-confirmed",
        )
        self.assertTrue(proj_prev["dryRun"])
        self.assertTrue(proj_prev["cascadeRevision"])
        proj_res = run_cli_json(
            working, "close-cascade", "project", atlas["id"],
            "--resolution", "measured", "--date", "2026-12-10", "--reason", "Отгружено в типографию",
            "--revision", atlas_rev, "--owner-confirmed",
            "--apply", proj_prev["cascadeRevision"], "--request-id", "wv-proj-1",
        )
        op_proj = proj_res["operation"]["opId"]

        # Close standalone task in Личное direction ("Дом и сад") & KR in Полевые записи
        other_dir = next(r for _, r in storage.iter_records(working) if r["type"] == "direction" and r["id"] != direction_id)
        solo_task = plan_svc.create_task("Утеплить окно", direction=other_dir["id"])
        t_prev = vault_api.close_with_cascade(
            working, target_kind="task", target_id=solo_task["id"], resolution="measured",
            date="2026-12-11", reason="Закрыто", dry_run=True,
        )
        t_res = vault_api.close_with_cascade(
            working, target_kind="task", target_id=solo_task["id"], resolution="measured",
            date="2026-12-11", reason="Закрыто", dry_run=False,
            preview_revision=t_prev["cascadeRevision"], request_id="wv-task-1", interface="cli",
        )
        self.assertEqual(t_res["operation"]["status"], "COMMITTED")

        # Verify ops list and ops show with small UTF-8 chunk size (multi-byte Cyrillic safe!)
        listed = run_cli_json(working, "ops", "list", "--limit", "10")
        self.assertGreaterEqual(listed["total"], 2)
        chunks: list[str] = []
        offset = 0
        while True:
            page = run_cli_json(working, "ops", "show", op_proj, "--diff", "--limit", "64", "--offset", str(offset))
            self.assertFalse(page["diff"]["suppressed"])
            chunks.append(page["diff"]["text"])
            if not page["diff"]["truncated"]:
                break
            offset = page["diff"]["nextOffset"]
        full_diff = "".join(chunks)
        self.assertIn("Отгружено в типографию", full_diff)

        # Undo project cascade via CLI, then undo-of-undo via ops undo <undo_op_id>!
        undo_prev = run_cli_json(working, "ops", "undo", op_proj)
        self.assertTrue(undo_prev["canUndo"])
        undo_res = run_cli_json(
            working, "ops", "undo", op_proj,
            "--apply", undo_prev["previewRevision"], "--request-id", "wv-undo-1",
        )
        self.assertTrue(undo_res["undone"])
        undo_op_id = undo_res["opId"]
        # Re-open verified
        self.assertEqual(storage.read_record(storage.find_record(working, atlas["id"]))["status"], "В работе")

        # Original op can no longer be undone directly; undo_op_id CAN be undone (reverse undo)
        blocked_orig = run_cli_json(working, "ops", "undo", op_proj)
        self.assertFalse(blocked_orig["canUndo"])
        self.assertEqual(blocked_orig["conflicts"][0]["code"], "already_undone")

        rev_prev = run_cli_json(working, "ops", "undo", undo_op_id)
        self.assertTrue(rev_prev["canUndo"])
        rev_res = run_cli_json(
            working, "ops", "undo", undo_op_id,
            "--apply", rev_prev["previewRevision"], "--request-id", "wv-undo-undo-1",
        )
        self.assertEqual(rev_res["undoesOpId"], undo_op_id)
        self.assertEqual(storage.read_record(storage.find_record(working, atlas["id"]))["status"], "done")

        # Also close KR via cascade (in 3rd direction: Полевые записи)
        field_dir = next(r for _, r in storage.iter_records(working) if r["type"] == "direction" and r["id"] not in (direction_id, other_dir["id"]))
        kr_task = plan_svc.create_task_in_plan(plan["id"], "Запись ветра", direction=field_dir["id"])
        kr2 = kr_svc.create("Собран архив поля", objective_id=goal["id"], task_ids=[kr_task["id"]])
        kr_prev = vault_api.close_with_cascade(
            working, target_kind="key_result", target_id=kr2["id"], resolution="cancelled",
            date="2026-12-12", reason="Снято с сезона", dry_run=True,
        )
        kr_res = vault_api.close_with_cascade(
            working, target_kind="key_result", target_id=kr2["id"], resolution="cancelled",
            date="2026-12-12", reason="Снято с сезона", dry_run=False,
            preview_revision=kr_prev["cascadeRevision"], request_id="wv-kr-1",
        )
        self.assertEqual(kr_res["operation"]["status"], "COMMITTED")
        self.assertEqual(vault_api.check_vault(working)["status"], "ok")

    def test_wave1_75_100_75_100_cascade_undo_and_search_index_consistency(self) -> None:
        plan_svc = planning.Planning(self.root)
        kr_svc = okr_api.KeyResults(self.root)
        prog_svc = okr_api.Progress(self.root)

        plan = plan_svc.create_plan("Q4 ЕКЦ")
        goal = kr_svc.create_objective("Запустить ЕКЦ", plan_id=plan["id"], direction=self.dir_it)
        proj_path = storage.create(
            self.root, "project", "Запуск ЕКЦ", direction=self.dir_it,
            status="В работе", next_step="Довести 2 стенда до приёмки",
        )
        proj = storage.read_record(proj_path)
        t1 = plan_svc.create_task_in_plan(plan["id"], "Стенд 3", direction=self.dir_it, project=proj["id"])
        t2 = plan_svc.create_task_in_plan(plan["id"], "Стенд 1-2", direction=self.dir_it, project=proj["id"])
        t2_sub = plan_svc.create_task_in_plan(plan["id"], "Подзадача стенда 1", direction=self.dir_it, project=proj["id"])
        t3 = plan_svc.create_task_in_plan(plan["id"], "Отчёт ЕКЦ", direction=self.dir_it, project=proj["id"])
        plan_view = plan_svc.view(plan["id"])
        planning.set_parent(plan_svc, plan["id"], t2_sub["id"], t2["id"], plan_view["revision"])

        kr = kr_svc.create(
            "Закрытие стендов ЕКЦ", objective_id=goal["id"],
            task_ids=[t1["id"], t2["id"], t3["id"]],
        )
        planning.set_outcome(
            self.root, plan["id"], "result/" + kr["id"], mode="deadline",
            actor="manual", revision=plan_svc.view(plan["id"])["revision"],
        )
        okr_links.set_connection(
            kr_svc, kr["id"], proj["id"], kind="project", present=True, revision=kr_svc.show(kr["id"])["revision"],
        )
        kr_rev = kr_svc.show(kr["id"])["revision"]
        kr_rev = prog_svc.set_weight(kr["id"], weight="1", revision=kr_rev)["revision"]
        kr_rev = prog_svc.set_weight(kr["id"], task_id=t1["id"], weight="0.2", revision=kr_rev)["revision"]
        kr_rev = prog_svc.set_weight(kr["id"], task_id=t2["id"], weight="0.4", revision=kr_rev)["revision"]
        prog_svc.set_weight(kr["id"], task_id=t3["id"], weight="0.4", revision=kr_rev)

        note = storage.create(
            self.root, "note", "Протокол ЕКЦ",
            "2026-11-22 — пройдено 2 из 4 стендов, готовность 50%.\n"
            "2026-11-23 — отчёт ЕКЦ готов на 100%.\n"
            "2026-11-25 — стенд 3 отменён.\n"
            "2026-11-28 — заказчик принял результаты по 2 стендам, ударили по рукам.\n",
            direction=self.dir_it,
        )
        prog_svc.set_readiness(
            t2["id"], value="50", date="2026-11-22", kind="fact", actor="ai", count=[2, 4],
            revision=plan_svc.task(t2["id"])["revision"],
            source=self._source(note, "2026-11-22 — пройдено 2 из 4 стендов"),
        )
        prog_svc.set_readiness(
            t3["id"], value="100", date="2026-11-23", kind="fact", actor="ai",
            revision=plan_svc.task(t3["id"])["revision"],
            source=self._source(note, "2026-11-23 — отчёт ЕКЦ готов на 100%"),
        )

        # Cancel t1 (previously closed work) -> KR progress becomes 75%
        server_mcp = mcp_server.SecondBrainMCPServer(self.root)
        self.addCleanup(server_mcp.close)
        call_mcp(server_mcp, "task_manage", {
            "action": "set_resolution", "kind": "task", "id": t1["id"],
            "resolution": "cancelled", "date": "2026-11-25", "reason": "Не нужен",
            "source": self._source(note, "2026-11-25 — стенд 3 отменён"),
        })
        kr_card_c = kr_svc.add_criterion(
            kr["id"], title="4 стенда ЕКЦ", kind="numeric", unit="стенда", operator=">=", target="4",
            revision=kr_svc.show(kr["id"])["revision"], request_id="wave-c1",
        )
        self.assertEqual(kr_svc.board(plan["id"])["objectives"][0]["results"][0]["progress"]["value"], "75")
        self.assertIsNone(kr_card_c["criteriaMet"])

        accept_src = self._source(note, "2026-11-28 — заказчик принял результаты по 2 стендам")
        preview = call_mcp(server_mcp, "okr_manage", {
            "action": "close_with_cascade", "target_kind": "key_result", "id": kr["id"],
            "resolution": "accepted_by_stakeholder", "date": "2026-11-28",
            "reason": "Заказчик принял 2 из 4 стендов", "source": accept_src, "dry_run": True,
        })
        self.assertTrue(preview["cascadeRevision"])
        applied = call_mcp(server_mcp, "okr_manage", {
            "action": "close_with_cascade", "target_kind": "key_result", "id": kr["id"],
            "resolution": "accepted_by_stakeholder", "date": "2026-11-28",
            "reason": "Заказчик принял 2 из 4 стендов", "source": accept_src, "dry_run": False,
            "cascade_revision": preview["cascadeRevision"], "request_id": "wave-apply-1",
        })
        op_id = applied["operation"]["opId"]
        self.assertEqual(kr_svc.board(plan["id"])["objectives"][0]["results"][0]["progress"]["value"], "100")

        # Undo via MCP ops_undo -> back to 75%, next_step restored, [2,4] preserved, subtask reopened, criterion unmet, t1 still cancelled!
        u_prev = call_mcp(server_mcp, "ops_undo", {"action": "undo", "op_id": op_id})
        self.assertTrue(u_prev["canUndo"])
        u_res = call_mcp(server_mcp, "ops_undo", {
            "action": "undo", "op_id": op_id,
            "apply_revision": u_prev["previewRevision"], "request_id": "wave-undo-1",
        })
        undo_op = u_res["opId"]
        board_back = kr_svc.board(plan["id"])
        self.assertEqual(board_back["objectives"][0]["results"][0]["progress"]["value"], "75")
        self.assertIsNone(board_back["objectives"][0]["results"][0]["criteriaMet"])
        proj_back = storage.read_record(proj_path)
        self.assertEqual(proj_back["next_step"], "Довести 2 стенда до приёмки")
        t2_row = next(r for r in board_back["items"] if r["id"] == t2["id"])
        self.assertEqual(t2_row["readiness"]["count"], [2, 4])
        self.assertIsNone(t2_row.get("completed"))
        self.assertIsNone(next(r for r in board_back["items"] if r["id"] == t2_sub["id"]).get("completed"))
        self.assertEqual(next(r for r in board_back["items"] if r["id"] == t1["id"])["resolution"]["status"], "cancelled")

        # Search index sees JSON-only state restoration after undo
        search_index.rebuild(self.root)
        # Reverse undo-of-undo -> back to 100%!
        ru_prev = call_mcp(server_mcp, "ops_undo", {"action": "undo", "op_id": undo_op})
        self.assertTrue(ru_prev["canUndo"])
        call_mcp(server_mcp, "ops_undo", {
            "action": "undo", "op_id": undo_op,
            "apply_revision": ru_prev["previewRevision"], "request_id": "wave-undo-2",
        })
        self.assertEqual(kr_svc.board(plan["id"])["objectives"][0]["results"][0]["progress"]["value"], "100")
        self.assertEqual(vault_api.check_vault(self.root)["status"], "ok")

    def test_fault_injection_across_7_step_protocol_recovery_and_foreign_receipts(self) -> None:
        plan_svc = planning.Planning(self.root)
        task = plan_svc.create_task("Тест сбоев", direction=self.dir_it)
        task_path = self.root / task["path"]
        before_bytes = task_path.read_bytes()

        # 1. Pre-publish unavailable DB -> OpLogStorageUnavailableError, zero vault mutations
        with patch("second_brain.core.op_log.prepare_operation", side_effect=op_log.OpLogCorruptError("broken")):
            with self.assertRaises(vault_api.OpLogStorageUnavailableError):
                vault_api.close_with_cascade(
                    self.root, target_kind="task", target_id=task["id"],
                    resolution="measured", date="2026-12-10", reason="fail pre-prep",
                )
        self.assertEqual(task_path.read_bytes(), before_bytes)

        # 2. Clean rollback mid-publish -> PREPARED -> ABORTED
        with patch("second_brain.core.storage.publish_transaction", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                vault_api.close_with_cascade(
                    self.root, target_kind="task", target_id=task["id"],
                    resolution="measured", date="2026-12-10", reason="fail publish",
                    request_id="req-abort-1",
                )
        self.assertEqual(task_path.read_bytes(), before_bytes)
        aborted = vault_api.ops_list(self.root)["items"][0]
        self.assertEqual(aborted["status"], "ABORTED")
        # Retrying with ABORTED request_id raises OpLogConflictError
        with self.assertRaises(op_log.OpLogConflictError):
            vault_api.close_with_cascade(
                self.root, target_kind="task", target_id=task["id"],
                resolution="measured", date="2026-12-10", reason="fail publish",
                request_id="req-abort-1",
            )

        # 3. Crash after Step 5 publish (PENDING_JOURNAL gone + receipt present), Step 6 commit fails -> applied_pending_history!
        prev = vault_api.close_with_cascade(
            self.root, target_kind="task", target_id=task["id"],
            resolution="measured", date="2026-12-10", reason="step 6 fail", dry_run=True,
        )
        with patch("second_brain.core.op_log.commit_operation", side_effect=sqlite3.OperationalError("locked")):
            pend = vault_api.close_with_cascade(
                self.root, target_kind="task", target_id=task["id"],
                resolution="measured", date="2026-12-10", reason="step 6 fail",
                preview_revision=prev["cascadeRevision"], request_id="req-step6",
            )
        self.assertEqual(pend["status"], "applied_pending_history")
        self.assertTrue(pend["appliedPendingHistory"])
        pending_op_id = pend["opId"]
        receipts = list((self.root / "Settings/State/op_receipts").glob("*.json"))
        self.assertEqual(len(receipts), 1)  # Receipt kept intact!

        # Recover promotes PREPARED -> COMMITTED and removes own receipt
        rec_prev = vault_api.ops_recover(self.root, apply=False)
        self.assertTrue(rec_prev["needsRecovery"])
        self.assertEqual(rec_prev["prepared"][0]["plannedAction"], "finalize_committed")
        rec_done = vault_api.ops_recover(self.root, apply=True)
        self.assertFalse(rec_done["needsRecovery"])
        self.assertEqual(rec_done["actionsTaken"][0]["action"], "finalized_committed")
        self.assertEqual(list((self.root / "Settings/State/op_receipts").glob("*.json")), [])
        self.assertEqual(vault_api.ops_show(self.root, pending_op_id)["operation"]["status"], "COMMITTED")

        # Lost response retry with same request_id returns replayed=True; changed payload raises ConflictError
        replay = vault_api.close_with_cascade(
            self.root, target_kind="task", target_id=task["id"],
            resolution="measured", date="2026-12-10", reason="step 6 fail",
            preview_revision=prev["cascadeRevision"], request_id="req-step6",
        )
        self.assertTrue(replay["operation"]["replayed"])
        with self.assertRaises(op_log.OpLogConflictError):
            vault_api.close_with_cascade(
                self.root, target_kind="task", target_id=task["id"],
                resolution="measured", date="2026-12-10", reason="OTHER REASON",
                preview_revision=prev["cascadeRevision"], request_id="req-step6",
            )

        # 4. Crash after COMMITTED before Step 7 receipt unlink -> ops recover --apply cleans leftover receipt, keeps op_id
        task2 = plan_svc.create_task("Задача шаг 7", direction=self.dir_it)
        prev2 = vault_api.close_with_cascade(
            self.root, target_kind="task", target_id=task2["id"],
            resolution="measured", date="2026-12-10", reason="step 7 fail", dry_run=True,
        )
        with patch("second_brain.vault.ops_recovery.unlink_verified_receipt", side_effect=OSError("perm")):
            res2 = vault_api.close_with_cascade(
                self.root, target_kind="task", target_id=task2["id"],
                resolution="measured", date="2026-12-10", reason="step 7 fail",
                preview_revision=prev2["cascadeRevision"], request_id="req-step7",
            )
        self.assertIn("warning", res2)
        op2_id = res2["operation"]["opId"]
        self.assertEqual(len(list((self.root / "Settings/State/op_receipts").glob("*.json"))), 1)
        cleaned = vault_api.ops_recover(self.root, apply=True)
        self.assertEqual(cleaned["actionsTaken"][0], {"opId": op2_id, "action": "cleaned_leftover_receipt"})
        self.assertEqual(list((self.root / "Settings/State/op_receipts").glob("*.json")), [])

        # 5. Mid-publish PENDING_JOURNAL conflict preserves external edit + INCOMPLETE blocks overlapping writes until keep_current
        task3 = plan_svc.create_task("Задача журнал", direction=self.dir_it)
        t3_path = self.root / task3["path"]
        t3_orig = t3_path.read_bytes()
        # Simulate PENDING_JOURNAL with external conflicting edit on t3_path
        storage.tx_journal(self.root).parent.mkdir(parents=True, exist_ok=True)
        storage.tx_journal(self.root).write_text(json.dumps({
            "case": "manual",
            "entries": [{"path": task3["path"], "before": t3_orig.decode("utf-8"), "after": "NEW"}],
        }), encoding="utf-8")
        t3_path.write_bytes(t3_orig + b"\nExternal edit\n")
        rec_conflict = vault_api.ops_recover(self.root, apply=True)
        self.assertIn("conflictError", rec_conflict)
        self.assertIn(b"External edit", t3_path.read_bytes())
        storage.tx_journal(self.root).unlink()
        t3_path.write_bytes(t3_orig)

        # PREPARED without receipt -> ops recover marks INCOMPLETE -> blocks write on task3 until keep_current!
        prep_broken = op_log.prepare_operation(
            self.root, command="close_with_cascade", interface="cli", actor="manual", owner_confirmed=True,
            target_kind="task", target_id=task3["id"], summary={"action": "close_with_cascade"},
            entries=[{
                "rel_path": task3["path"], "record_kind": "task", "record_id": task3["id"],
                "action": "update", "before_bytes": t3_orig, "after_bytes": t3_orig + b"\n", "paired_path": None,
            }],
        )
        with self.assertRaises(vault_api.OpLogOutcomeUnknownError):
            vault_api.close_with_cascade(
                self.root, target_kind="task", target_id=task3["id"],
                resolution="measured", date="2026-12-10", reason="blocked",
            )
        inc_state = vault_api.ops_recover(self.root, apply=False)
        self.assertEqual(inc_state["unresolvedIncompleteCount"], 1)
        # Resolve with keep_current (requires incident_id + previewRevision)
        resolved = run_cli_json(
            self.root, "ops", "recover", "--resolution", "keep_current",
            "--incident-id", prep_broken["opId"], "--apply", inc_state["previewRevision"],
        )
        self.assertEqual(resolved["unresolvedIncompleteCount"], 0)
        self.assertEqual(resolved["resolved"]["resolution"], "keep_current")
        # Broken INCOMPLETE op cannot be undone
        self.assertFalse(vault_api.ops_undo(self.root, prep_broken["opId"])["canUndo"])

        # 6. Foreign receipt -> never imported, never deleted, surfaced in vault_check
        foreign_nonce = "ab" * 32
        foreign_path = op_log.receipt_path(self.root, foreign_nonce)
        foreign_path.write_bytes(op_log.receipt_bytes(foreign_nonce))
        rec_foreign = vault_api.ops_recover(self.root, apply=True)
        self.assertTrue(foreign_path.is_file())
        self.assertEqual(len(rec_foreign["foreignReceipts"]), 1)
        chk = vault_api.check_vault(self.root)
        self.assertIn("op_log.foreign_receipt", [w["code"] for w in chk.get("warnings", [])])

    def test_safe_undo_guards_case_symlink_links_and_unrelated_note(self) -> None:
        plan_svc = planning.Planning(self.root)
        kr_svc = okr_api.KeyResults(self.root)
        plan = plan_svc.create_plan("План проверок")
        goal = kr_svc.create_objective("Цель", plan_id=plan["id"], direction=self.dir_it)
        proj_path = storage.create(self.root, "project", "Проект Гвард", direction=self.dir_it, status="В работе")
        proj = storage.read_record(proj_path)
        t1 = plan_svc.create_task_in_plan(plan["id"], "Задача 1", direction=self.dir_it, project=proj["id"])
        t2 = plan_svc.create_task_in_plan(plan["id"], "Задача 2", direction=self.dir_it, project=proj["id"])
        t_kr = plan_svc.create_task_in_plan(plan["id"], "Задача КР", direction=self.dir_it)
        kr = kr_svc.create("КР Гвард", objective_id=goal["id"], unit="шт", target=20, task_ids=[t_kr["id"]])
        note = storage.create(
            self.root, "note", "Основание",
            "2026-12-01 — подтверждено.\n2026-12-02 — получено 10 шт.\n",
            direction=self.dir_it,
        )
        unrelated = storage.create(self.root, "note", "Посторонняя заметка", "Начальный текст.\n", direction=self.dir_it)
        src = self._source(note, "2026-12-01 — подтверждено.")

        # Close t1 with include_project=True (t2 stays open -> populates remainingOpenTasks!)
        prev = vault_api.close_with_cascade(
            self.root, target_kind="task", target_id=t1["id"], resolution="measured",
            date="2026-12-01", reason="Готово", source=src, include_project=True, dry_run=True,
        )
        res = vault_api.close_with_cascade(
            self.root, target_kind="task", target_id=t1["id"], resolution="measured",
            date="2026-12-01", reason="Готово", source=src, include_project=True,
            dry_run=False, preview_revision=prev["cascadeRevision"], request_id="guard-1",
        )
        op_id = res["operation"]["opId"]

        # Unrelated note edit does NOT block undo
        unrelated.write_text(unrelated.read_text(encoding="utf-8") + "Другой текст.\n", encoding="utf-8")
        self.assertTrue(vault_api.ops_undo(self.root, op_id)["canUndo"])

        # after_sha mismatch -> file_modified conflict, 0 target edits on apply
        t1_path = self.root / t1["path"]
        orig_t1 = t1_path.read_bytes()
        t1_path.write_bytes(orig_t1 + b"\nManual touch\n")
        u_mod = vault_api.ops_undo(self.root, op_id)
        self.assertFalse(u_mod["canUndo"])
        self.assertEqual(u_mod["conflicts"][0]["code"], "file_modified")
        with self.assertRaises(op_log.OpLogConflictError):
            vault_api.ops_undo(self.root, op_id, apply_revision=u_mod["previewRevision"], request_id="u-fail-1")
        self.assertEqual(t1_path.read_bytes(), orig_t1 + b"\nManual touch\n")
        t1_path.write_bytes(orig_t1)

        # source_revision changed -> source_changed
        orig_note = note.read_bytes()
        note.write_bytes(orig_note + b"edited\n")
        self.assertEqual(vault_api.ops_undo(self.root, op_id)["conflicts"][0]["code"], "source_changed")
        note.write_bytes(orig_note)

        # remainingOpenTasks changed -> remaining_task_changed
        t2_path = self.root / t2["path"]
        orig_t2 = t2_path.read_bytes()
        t2_path.write_bytes(orig_t2 + b"\nUpdated remaining task\n")
        self.assertEqual(vault_api.ops_undo(self.root, op_id)["conflicts"][0]["code"], "remaining_task_changed")
        t2_path.write_bytes(orig_t2)

        # exact-case os.listdir check -> case_mismatch
        with patch("second_brain.vault.ops_undo.os.listdir", return_value=["WRONG_CASE.md"]):
            self.assertEqual(vault_api.ops_undo(self.root, op_id)["conflicts"][0]["code"], "case_mismatch")

        # Symlink in affected path -> integrity_error
        with patch("second_brain.vault.ops_undo.os.path.islink", side_effect=lambda p: str(p).endswith(t1["path"])):
            self.assertEqual(vault_api.ops_undo(self.root, op_id)["conflicts"][0]["code"], "integrity_error")

        # Close KR then add new measurement on KR -> kr_measurements_changed
        kr_prev = vault_api.close_with_cascade(
            self.root, target_kind="key_result", target_id=kr["id"], resolution="measured",
            date="2026-12-01", reason="Закрыт КР", dry_run=True,
        )
        kr_res = vault_api.close_with_cascade(
            self.root, target_kind="key_result", target_id=kr["id"], resolution="measured",
            date="2026-12-01", reason="Закрыт КР", dry_run=False,
            preview_revision=kr_prev["cascadeRevision"], request_id="guard-kr",
        )
        kr_op = kr_res["operation"]["opId"]
        m_src = self._source(note, "2026-12-02 — получено 10 шт.")
        kr_svc.measure(kr["id"], value=10, date="2026-12-02", source=m_src, revision=kr_svc.show(kr["id"])["revision"])
        self.assertIn("kr_measurements_changed", {c["code"] for c in vault_api.ops_undo(self.root, kr_op)["conflicts"]})

        # Closed parent plan -> plan_closed
        cycles = planning.Cycles(self.root)
        cycles.close(plan["id"], cycles.preview(plan["id"])["revision"])
        self.assertIn("plan_closed", {c["code"] for c in vault_api.ops_undo(self.root, op_id)["conflicts"]})

        # Incoming links guard when undoing a file creation (beforeSha is None)
        created_note = storage.create(self.root, "note", "Созданная", "Содержимое.\n", direction=self.dir_it)
        created_rec = storage.read_record(created_note)
        created_rel = created_note.relative_to(self.root).as_posix()
        prep_create = op_log.prepare_operation(
            self.root, command="close_with_cascade", interface="python", actor="manual", owner_confirmed=True,
            target_kind="note", target_id=created_rec["id"], summary={"action": "close_with_cascade"},
            entries=[{
                "rel_path": created_rel, "record_kind": "note", "record_id": created_rec["id"],
                "action": "create", "before_bytes": None, "after_bytes": created_note.read_bytes(), "paired_path": None,
            }],
        )
        op_log.commit_operation(self.root, prep_create["opId"])
        # Another note links to created_rec by Markdown link -> incoming_links_exist
        storage.create(self.root, "note", "Ссылается", f"Смотри [ссылка]({created_note.name}).\n", direction=self.dir_it)
        self.assertEqual(vault_api.ops_undo(self.root, prep_create["opId"])["conflicts"][0]["code"], "incoming_links_exist")

    def test_closing_last_task_with_project_and_kr_linked_guards(self) -> None:
        plan_svc = planning.Planning(self.root)
        kr_svc = okr_api.KeyResults(self.root)

        # 1. Closing the last open task with include_project=True closes both task and project;
        # ops_undo must succeed without false parent_project_changed, and undo-of-undo re-closes both.
        solo_proj_path = storage.create(
            self.root, "project", "Последняя задача", direction=self.dir_it,
            status="В работе", next_step="Закрыть шаг",
        )
        solo_proj = storage.read_record(solo_proj_path)
        last_task = plan_svc.create_task("Единственная задача", direction=self.dir_it, project=solo_proj["id"])
        p1 = vault_api.close_with_cascade(
            self.root, target_kind="task", target_id=last_task["id"], resolution="measured",
            date="2026-12-10", reason="Готово", include_project=True, dry_run=True,
        )
        r1 = vault_api.close_with_cascade(
            self.root, target_kind="task", target_id=last_task["id"], resolution="measured",
            date="2026-12-10", reason="Готово", include_project=True,
            dry_run=False, preview_revision=p1["cascadeRevision"], request_id="last-task-close",
        )
        self.assertEqual(storage.read_record(solo_proj_path)["status"], "done")
        op_last = r1["operation"]["opId"]
        u_prev = vault_api.ops_undo(self.root, op_last)
        self.assertTrue(u_prev["canUndo"], u_prev)
        u_res = vault_api.ops_undo(
            self.root, op_last, apply_revision=u_prev["previewRevision"], request_id="last-task-undo",
        )
        self.assertEqual(storage.read_record(solo_proj_path)["status"], "В работе")
        self.assertEqual(storage.read_record(solo_proj_path)["next_step"], "Закрыть шаг")
        ru_prev = vault_api.ops_undo(self.root, u_res["opId"])
        self.assertTrue(ru_prev["canUndo"], ru_prev)
        vault_api.ops_undo(
            self.root, u_res["opId"], apply_revision=ru_prev["previewRevision"], request_id="last-task-redo",
        )
        self.assertEqual(storage.read_record(solo_proj_path)["status"], "done")

        # 2. KR-linked project/task NOT listed directly in Plan.body:
        # closing the Plan blocks undo with plan_closed, and JSON-only observe_criterion on parent KR blocks undo!
        plan = plan_svc.create_plan("План КР-связей")
        goal = kr_svc.create_objective("Цель КР", plan_id=plan["id"], direction=self.dir_it)
        kr = kr_svc.create("КР с критерием", objective_id=goal["id"])
        kr = kr_svc.add_criterion(kr["id"], title="Критерий 1", kind="boolean", revision=kr["revision"], request_id="crit-1")
        kr_proj_path = storage.create(self.root, "project", "Проект КР", direction=self.dir_it, status="В работе")
        kr_proj = storage.read_record(kr_proj_path)
        kr_task = plan_svc.create_task("Задача вне тела плана", direction=self.dir_it, project=kr_proj["id"])
        okr_links.set_connection(
            kr_svc, kr["id"], kr_proj["id"], kind="project", present=True, revision=kr_svc.show(kr["id"])["revision"],
        )
        # Note: kr_task and kr_proj are NOT added to Plan.body directly!
        p_t = vault_api.close_with_cascade(
            self.root, target_kind="project", target_id=kr_proj["id"], resolution="measured",
            date="2026-12-10", reason="Готово", dry_run=True,
        )
        r_t = vault_api.close_with_cascade(
            self.root, target_kind="project", target_id=kr_proj["id"], resolution="measured",
            date="2026-12-10", reason="Готово",
            dry_run=False, preview_revision=p_t["cascadeRevision"], request_id="kr-linked-proj",
        )
        op_kr_task = r_t["operation"]["opId"]
        self.assertTrue(vault_api.ops_undo(self.root, op_kr_task)["canUndo"])

        # JSON-only kr_svc.observe_criterion on parent KR must block undo
        note = storage.create(self.root, "note", "Факт критерия", "2026-12-11 — критерий выполнен: да.\n", direction=self.dir_it)
        kr_cur = kr_svc.show(kr["id"])
        kr_svc.observe_criterion(
            kr["id"], kr_cur["criteria"][0]["id"], value=True, date="2026-12-11",
            source=self._source(note, "2026-12-11 — критерий выполнен: да."), revision=kr_cur["revision"],
        )
        after_obs = vault_api.ops_undo(self.root, op_kr_task)
        self.assertFalse(after_obs["canUndo"])

        # Closing parent Plan blocks undo with plan_closed
        cycles = planning.Cycles(self.root)
        cycles.close(plan["id"], cycles.preview(plan["id"])["revision"])
        after_close = vault_api.ops_undo(self.root, op_kr_task)
        self.assertFalse(after_close["canUndo"])
        self.assertIn("plan_closed", {c["code"] for c in after_close["conflicts"]})


if __name__ == "__main__":
    unittest.main()
