from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples import working_vault
from second_brain.core import draft_store, op_log, op_log_db, storage
from second_brain.planning.api import Cycles, Planning
from second_brain.reports import api as reports_api
from second_brain.vault import api as vault_api


class DraftTransactionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = storage.initialize(self.base / "vault")
        self.state_home = self.base / "state_home"
        env_patch = patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(self.state_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.planning = Planning(self.root)
        self.cycles = Cycles(self.root)

    def _close_plan(self, title: str, tasks: list[dict], day: int = 16) -> str:
        plan = self.planning.create_plan(title)
        for task in tasks:
            self.planning.add_task(plan["id"], task["id"])
        stamp = datetime(2026, 11, day, 10, tzinfo=timezone.utc)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return stamp.astimezone(tz)

        with patch("second_brain.planning.cycles.datetime", Clock):
            self.cycles.close(plan["id"], self.cycles.preview(plan["id"])["revision"])
        return str(plan["id"])

    def _snapshot_tree(self, root: Path) -> dict[str, bytes]:
        snap: dict[str, bytes] = {}
        for path in sorted(root.rglob("*")):
            if path.is_file():
                snap[path.relative_to(root).as_posix()] = path.read_bytes()
        return snap

    def _stage_and_validate(self, plan_id: str, *, approval_mode: str = "owner_review", intent: str = "Недельный обзор") -> tuple[dict, dict, dict]:
        created = vault_api.create_draft(
            self.root, scenario="weekly-review", intent=intent,
            approval_mode=approval_mode, actor="manual", interface="cli",
        )
        staged = vault_api.stage_weekly_review_draft(self.root, plan_id, draft_id=created["draftId"], generation=0)
        validated = vault_api.validate_draft(self.root, created["draftId"], 1, persist=True, personal=True)
        diff = vault_api.diff_draft(self.root, created["draftId"], personal=True, session_scope="owner-sess-1")
        return created, staged, diff

    def test_pre_1a3_compat_external_db_binding_mismatch_and_detach(self) -> None:
        # Create pre-1A.3 DB (only core op_log tables, no draft tables) outside vault
        prep = op_log.prepare_operation(
            self.root, command="close_with_cascade", interface="cli", actor="manual",
            owner_confirmed=True, target_kind="task", target_id="t-pre",
            summary={"action": "close_with_cascade"},
            entries=[{"rel_path": "Tasks/T.md", "record_kind": "task", "record_id": "t-pre",
                      "action": "update", "before_bytes": b"a", "after_bytes": b"b", "paired_path": None}],
        )
        op_log.commit_operation(self.root, prep["opId"])
        db_path = op_log_db.resolve_op_log_db_path(self.root)
        self.assertNotIn(self.root, db_path.parents)
        self.assertEqual(db_path.parent.parent, self.state_home)

        with closing(sqlite3.connect(db_path)) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertTrue(op_log_db.REQUIRED_TABLES <= tables)
            self.assertFalse({"drafts", "generations"} & tables)

        # Read-only queries against pre-1A.3 DB return empty without failing or creating tables
        self.assertEqual(draft_store.list_drafts(self.root)["items"], [])
        self.assertIsNone(draft_store.get_draft(self.root, "missing"))
        self.assertEqual(vault_api.pending_drafts_summary(self.root)["count"], 0)
        self.assertEqual(draft_store.prune_drafts(self.root)["candidateCount"], 0)
        with closing(sqlite3.connect(db_path)) as conn:
            tables_after_ro = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertFalse({"drafts", "generations"} & tables_after_ro)

        # First draft write idempotently creates tables and preserves SCHEMA_VERSION=1
        d1 = vault_api.create_draft(self.root, scenario="weekly-review", intent="Первый")
        d2 = vault_api.create_draft(self.root, scenario="weekly-review", intent="Второй")
        self.assertEqual((d1["generation"], d2["generation"]), (0, 0))
        with closing(sqlite3.connect(db_path)) as conn:
            meta = dict(conn.execute("SELECT key, value FROM schema_meta").fetchall())
            self.assertEqual(meta["schema_version"], "1")
            tables_after_w = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertTrue({"drafts", "generations", "validation", "decisions", "review_items"} <= tables_after_w)

        # Backup restore into same path changes inode -> OpLogBindingError / ConflictError -> ops detach resolves
        copy = self.base / "vault_copy"
        shutil.copytree(self.root, copy)
        shutil.rmtree(self.root)
        copy.rename(self.root)
        with self.assertRaises(op_log_db.OpLogBindingError):
            draft_store.list_drafts(self.root, allow_binding_mismatch=False)
        with self.assertRaises(storage.ConflictError):
            vault_api.create_draft(self.root, scenario="weekly-review")
        with self.assertRaises(storage.ConflictError):
            vault_api.validate_draft(self.root, d1["draftId"], persist=False)

        preview = vault_api.ops_detach(self.root, apply=False)
        self.assertTrue(preview["bindingMismatch"])
        applied = vault_api.ops_detach(self.root, apply=True)
        self.assertTrue(applied["detached"])
        self.assertEqual(vault_api.list_drafts(self.root)["total"], 0)
        d3 = vault_api.create_draft(self.root, scenario="weekly-review", intent="После detach")
        self.assertEqual(d3["status"], "open")

    def test_pure_prepare_closed_plan_loopback_rejection_and_report_save_draft_unchanged(self) -> None:
        task = self.planning.create_task("Проверить макет", due="2026-11-20")
        open_plan = self.planning.create_plan("Открытый план")
        self.planning.add_task(open_plan["id"], task["id"])

        created = vault_api.create_draft(self.root, scenario="weekly-review", intent="Закрытый план")
        with self.assertRaises(ValueError):
            reports_api.prepare_weekly_review_plan(self.root, open_plan["id"], for_draft=True)
        with self.assertRaises(ValueError):
            vault_api.stage_weekly_review_draft(self.root, open_plan["id"], draft_id=created["draftId"], generation=0)

        closed_id = self._close_plan("Закрытый", [task], 16)
        for bad_url in ("http://127.0.0.1:8765", "http://localhost:9000/", "http://[::1]:8080/"):
            with self.subTest(bad_url=bad_url), self.assertRaises(ValueError):
                reports_api.prepare_weekly_review_plan(self.root, closed_id, gantt_url=bad_url, for_draft=True)
            with self.subTest(bad_url=bad_url), self.assertRaises(ValueError):
                vault_api.stage_weekly_review_draft(
                    self.root, closed_id, draft_id=created["draftId"], generation=0, gantt_url=bad_url,
                )

        # Pure prepare & stage cause zero live disk mutations and produce deterministic <title>.md path
        before_snap = self._snapshot_tree(self.root)
        prep = reports_api.prepare_weekly_review_plan(self.root, closed_id, for_draft=True)
        self.assertFalse(prep["replayed"])
        self.assertEqual(self._snapshot_tree(self.root), before_snap)
        self.assertEqual(prep["baseVersions"][prep["relPath"]], None)
        self.assertIn(prep["issueId"], prep["claimedIds"])
        self.assertIn(prep["relPath"], prep["claimedIds"])
        self.assertTrue(prep["relPath"].startswith("Reports/Collections/WeeklyReviews/"))
        self.assertNotIn(f"({prep['issueId']})", prep["relPath"])

        staged = vault_api.stage_weekly_review_draft(self.root, closed_id, draft_id=created["draftId"], generation=0)
        self.assertEqual(self._snapshot_tree(self.root), before_snap)
        self.assertFalse(storage.tx_journal(self.root).exists())
        self.assertTrue(staged["staged"])
        self.assertFalse(staged["saved"])
        self.assertEqual(staged["generation"], 1)

        # Embedded loopback URL in staged markdown is also caught by validate_draft
        bad_draft = vault_api.create_draft(self.root, scenario="weekly-review", intent="Bad URL")
        bad_bytes = prep["contentBytes"].replace(b"## ", b"http://127.0.0.1:8765/#plan\n\n## ", 1)
        draft_store.stage_generation(
            self.root, bad_draft["draftId"], expected_generation=0,
            entries=[{"rel_path": prep["relPath"], "record_kind": "weekly_review", "record_id": prep["issueId"],
                      "action": "create", "before_bytes": None, "after_bytes": bad_bytes, "paired_path": None}],
            guards=prep["guards"], base_versions=prep["baseVersions"], claimed_ids=prep["claimedIds"], summary="bad",
        )
        val_bad = vault_api.validate_draft(self.root, bad_draft["draftId"], 1, persist=False)
        self.assertFalse(val_bad["ok"])
        self.assertTrue(any(c["code"] == "ephemeral_gantt_url_forbidden" for c in val_bad["conflicts"]))

        # report-save --draft boolean editorial status remains unchanged
        tpl = reports_api.list_templates(self.root)["items"][0]
        editorial = reports_api.save_issue(
            self.root, title="Черновой выпуск", template_id=tpl["id"],
            template_version=tpl["version"], body="Текст выпуска.", draft=True,
        )
        self.assertEqual(editorial["editorialStatus"], "draft")
        self.assertEqual(reports_api.get_issue(self.root, editorial["id"])["editorialStatus"], "draft")
        self.assertTrue((self.root / editorial["path"]).is_file())

    def test_generations_validation_persistence_and_16kb_utf8_diff_chunking(self) -> None:
        # Build a task with > 20 KiB of Cyrillic text so weekly review diff exceeds 16 KiB UTF-8
        big_tasks = []
        for idx in range(18):
            long_title = f"Длинная кириллическая задача {idx:02d} " + ("проверка-маршрута-атласа-" * 20)
            big_tasks.append(self.planning.create_task(long_title, due="2026-11-20"))
        plan_id = self._close_plan("Большой план", big_tasks, 16)

        created = vault_api.create_draft(self.root, scenario="weekly-review", intent="Проверка поколений")
        did = created["draftId"]
        self.assertEqual((created["generation"], created["status"]), (0, "open"))

        # Empty generation=0 cannot be validated with persist=True or committed
        ro_zero = vault_api.validate_draft(self.root, did, persist=False)
        self.assertFalse(ro_zero["ok"])
        self.assertEqual(ro_zero["conflicts"][0]["code"], "empty_draft")
        with self.assertRaises(storage.ConflictError):
            vault_api.validate_draft(self.root, did, persist=True)
        with self.assertRaises(storage.ConflictError):
            vault_api.commit_draft(
                self.root, did, review_revision=ro_zero["reviewRevision"], request_id="empty-commit",
                owner_session="owner-1", interface="web", actor="manual",
            )

        staged = vault_api.stage_weekly_review_draft(self.root, plan_id, draft_id=did, generation=0)
        self.assertEqual(staged["generation"], 1)

        # persist=False leaves DB validation table empty & draft status 'open'
        val_ro = vault_api.validate_draft(self.root, did, 1, persist=False)
        self.assertTrue(val_ro["ok"])
        self.assertFalse(val_ro["persisted"])
        self.assertEqual(val_ro["status"], "open")
        db_path = op_log_db.resolve_op_log_db_path(self.root)
        with closing(sqlite3.connect(db_path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM validation WHERE draft_id=?", (did,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT status FROM drafts WHERE draft_id=?", (did,)).fetchone()[0], "open")

        # persist=True records validation & transitions status -> 'validated'
        val_rw = vault_api.validate_draft(self.root, did, 1, persist=True)
        self.assertTrue(val_rw["ok"])
        self.assertTrue(val_rw["persisted"])
        self.assertEqual(val_rw["status"], "validated")
        with closing(sqlite3.connect(db_path)) as conn:
            vrow = conn.execute("SELECT ok, rules_version FROM validation WHERE draft_id=? AND generation=1", (did,)).fetchone()
            self.assertEqual(tuple(vrow), (1, 1))

        # 16 KiB UTF-8 character-safe byte chunking across multi-byte Cyrillic lines
        full_chunks: list[str] = []
        offset = 0
        pages = 0
        while True:
            page = vault_api.diff_draft(self.root, did, diff_limit=16384, diff_offset=offset)
            self.assertEqual(page["limit"], 20)
            self.assertEqual(page["total"], 1)
            chunk_text = page["diff"]["text"]
            self.assertLessEqual(len(chunk_text.encode("utf-8")), 16384)
            full_chunks.append(chunk_text)
            pages += 1
            if not page["diff"]["truncated"]:
                break
            self.assertGreater(page["diff"]["nextOffset"], offset)
            offset = page["diff"]["nextOffset"]
        self.assertGreaterEqual(pages, 2)
        reconstructed = "".join(full_chunks)
        self.assertEqual(len(reconstructed.encode("utf-8")), page["diff"]["total"])
        self.assertIn("Длинная кириллическая задача 17", reconstructed)

    def test_external_target_conflict_clears_approvals_and_refuses_commit(self) -> None:
        task = self.planning.create_task("Проверить конфликт", due="2026-11-20")
        plan_id = self._close_plan("План с конфликтом", [task], 16)
        created, staged, diff = self._stage_and_validate(plan_id)
        did = created["draftId"]

        # Seed a prior approved decision row to verify external conflict clears approvals
        db_path = op_log_db.resolve_op_log_db_path(self.root)
        with op_log_db.write_tx(self.root) as (conn, binding, _):
            conn.execute(
                "INSERT INTO decisions (decision_id,binding,draft_id,generation,manifest_sha256,review_revision,decision,owner_actor,interface,session_id,decided_at,request_id,op_id,reason) "
                "VALUES ('dec-prev',?,?,1,?,?,'approved','owner','web','owner-sess-1','2026-11-16T10:00:00+00:00','r-prev',NULL,'pre')",
                (binding, did, diff["manifestSha256"], diff["reviewRevision"]),
            )

        # External creation of <title>.md between prepare and commit
        target = self.root / staged["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("---\ntype: note\nid: ext-1\ntitle: Внешний файл\n---\nЗанято.\n", encoding="utf-8")

        with self.assertRaises(storage.ConflictError):
            vault_api.commit_draft(
                self.root, did, review_revision=diff["reviewRevision"], request_id="commit-after-ext",
                owner_session="owner-sess-1", interface="web", actor="manual",
            )
        after = vault_api.show_draft(self.root, did, personal=True)
        self.assertEqual(after["status"], "conflicted")
        self.assertFalse(any(d["decision"] == "approved" for d in after["decisions"]))
        with closing(sqlite3.connect(db_path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM decisions WHERE draft_id=? AND decision='approved'", (did,)).fetchone()[0], 0)

    def test_commit_replay_undo_undo_of_undo_abort_incomplete_gc_prune_and_interactive_gate(self) -> None:
        task = self.planning.create_task("Проверить публикацию", due="2026-11-20")
        plan_id = self._close_plan("План публикации", [task], 16)

        # Interactive mode refused without Settings/Drafts.md, allowed with allow_interactive: true
        with self.assertRaises(vault_api.OpLogVisibilityError):
            vault_api.create_draft(self.root, scenario="weekly-review", approval_mode="interactive", actor="manual", interface="cli")
        drafts_cfg = self.root / "Settings/Drafts.md"
        drafts_cfg.write_text("---\ntype: settings\nallow_interactive: true\n---\n", encoding="utf-8")
        inter = vault_api.create_draft(self.root, scenario="weekly-review", approval_mode="interactive", actor="manual", interface="cli")
        self.assertEqual(inter["approvalMode"], "interactive")
        # Scheduled / AI always forced or refused interactive
        sched = vault_api.create_draft(self.root, scenario="weekly-review", approval_mode="interactive", source_job="weekly-review", interface="scheduled")
        self.assertEqual(sched["approvalMode"], "owner_review")
        with self.assertRaises(vault_api.OpLogVisibilityError):
            vault_api.create_draft(self.root, scenario="weekly-review", approval_mode="interactive", actor="ai", interface="cli")

        # 1. Pre-publish clean abort returns draft to 'open' and clears approved decisions
        d_abort = vault_api.create_draft(self.root, scenario="weekly-review", intent="Авария до записи")
        vault_api.stage_weekly_review_draft(self.root, plan_id, draft_id=d_abort["draftId"], generation=0)
        vault_api.validate_draft(self.root, d_abort["draftId"], 1, persist=True)
        diff_a = vault_api.diff_draft(self.root, d_abort["draftId"], personal=True, session_scope="s1")
        with patch("second_brain.core.storage.publish_transaction", side_effect=RuntimeError("simulated pre-write fail")):
            with self.assertRaises(RuntimeError):
                vault_api.commit_draft(
                    self.root, d_abort["draftId"], review_revision=diff_a["reviewRevision"],
                    request_id="abort-req-1", owner_session="s1", interface="web", actor="manual",
                )
        reloaded_a = vault_api.show_draft(self.root, d_abort["draftId"], personal=True)
        self.assertEqual(reloaded_a["status"], "open")
        self.assertEqual(reloaded_a["decisions"], [])

        # 2. Successful commit -> 1 op_id, atomic committed, replay, undo + undo-of-undo
        vault_api.validate_draft(self.root, d_abort["draftId"], 1, persist=True)
        diff_ok = vault_api.diff_draft(self.root, d_abort["draftId"], personal=True, session_scope="s1")
        committed = vault_api.commit_draft(
            self.root, d_abort["draftId"], review_revision=diff_ok["reviewRevision"],
            request_id="commit-req-1", owner_session="s1", interface="web", actor="manual",
        )
        self.assertTrue(committed["committed"])
        self.assertFalse(committed["replayed"])
        op_id = committed["opId"]
        report_file = self.root / committed["path"]
        self.assertTrue(report_file.is_file())
        self.assertEqual(vault_api.show_draft(self.root, d_abort["draftId"], personal=True)["status"], "committed")
        self.assertEqual(vault_api.show_draft(self.root, d_abort["draftId"], personal=True)["committedOpId"], op_id)

        # Replay on same request_id + staging replay on same closed plan
        replay = vault_api.commit_draft(
            self.root, d_abort["draftId"], review_revision=diff_ok["reviewRevision"],
            request_id="commit-req-1", owner_session="s1", interface="web", actor="manual",
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["opId"], op_id)
        stage_replay = vault_api.stage_weekly_review_draft(self.root, plan_id, draft_id=inter["draftId"], generation=0)
        self.assertTrue(stage_replay["replayed"])
        self.assertTrue(stage_replay["saved"])
        self.assertFalse(stage_replay["staged"])

        # Undo + undo-of-undo
        u_prev = vault_api.ops_undo(self.root, op_id, personal=True)
        self.assertTrue(u_prev["canUndo"])
        u_app = vault_api.ops_undo(
            self.root, op_id, apply_revision=u_prev["previewRevision"], request_id="undo-1",
            personal=True, interface="web", actor="manual", owner_confirmed=True,
        )
        self.assertTrue(u_app["undone"])
        self.assertFalse(report_file.exists())
        u2_prev = vault_api.ops_undo(self.root, u_app["opId"], personal=True)
        self.assertTrue(u2_prev["canUndo"])
        vault_api.ops_undo(
            self.root, u_app["opId"], apply_revision=u2_prev["previewRevision"], request_id="undo-2",
            personal=True, interface="web", actor="manual", owner_confirmed=True,
        )
        self.assertTrue(report_file.is_file())

        # 3. Ambiguous mid-publish INCOMPLETE blocks draft until ops_recover
        task2 = self.planning.create_task("Вторая задача", due="2026-11-21")
        plan2 = self._close_plan("План INCOMPLETE", [task2], 18)
        d_inc, _, diff_inc = self._stage_and_validate(plan2)
        inc_did = d_inc["draftId"]

        def _ambiguous_publish(vault_root: Path, ops_list: list) -> None:
            # Write receipt/journal artifact so is_cleanly_aborted is False -> mark_incomplete
            receipt_p = ops_list[-1][0]
            receipt_p.parent.mkdir(parents=True, exist_ok=True)
            receipt_p.write_bytes(ops_list[-1][2])
            raise OSError("power loss after receipt")

        with patch("second_brain.core.storage.publish_transaction", side_effect=_ambiguous_publish):
            with self.assertRaises(vault_api.OpLogOutcomeUnknownError):
                vault_api.commit_draft(
                    self.root, inc_did, review_revision=diff_inc["reviewRevision"],
                    request_id="inc-req-1", owner_session="owner-sess-1", interface="web", actor="manual",
                )
        blocked = vault_api.show_draft(self.root, inc_did, personal=True)
        self.assertEqual(blocked["status"], "committing")
        self.assertTrue(blocked["hasIncompleteOp"])
        with self.assertRaises(storage.ConflictError):
            vault_api.validate_draft(self.root, inc_did, 1, persist=True)
        with self.assertRaises(vault_api.OpLogOutcomeUnknownError):
            vault_api.commit_draft(
                self.root, inc_did, review_revision=diff_inc["reviewRevision"],
                request_id="inc-req-2", owner_session="owner-sess-1", interface="web", actor="manual",
            )
        with self.assertRaises(vault_api.OpLogOutcomeUnknownError):
            vault_api.discard_draft(self.root, inc_did, review_revision=diff_inc["reviewRevision"])

        rec_prev = vault_api.ops_recover(self.root, apply=False, personal=True)
        self.assertEqual(rec_prev["unresolvedIncompleteCount"], 1)
        vault_api.ops_recover(
            self.root, resolution="keep_current", incident_id="INC-1",
            preview_revision=rec_prev["previewRevision"], op_id=blocked["incompleteOpId"], personal=True,
        )
        self.assertEqual(vault_api.show_draft(self.root, inc_did, personal=True)["status"], "conflicted")

        # 4. apply_gc preserves active draft blobs & draft prune 14d/30d rules
        task3 = self.planning.create_task("Активный черновик", due="2026-11-22")
        plan3 = self._close_plan("План GC", [task3], 19)
        d_active = vault_api.create_draft(self.root, scenario="weekly-review", intent="Активный для GC")
        vault_api.stage_weekly_review_draft(self.root, plan3, draft_id=d_active["draftId"], generation=0)
        active_loaded = draft_store.get_draft(self.root, d_active["draftId"])
        active_sha = active_loaded["generationData"]["manifest"][0]["after_sha"]

        # Age a standalone old op to 45d for apply_gc; verify terminal draft immutability trigger and prune 14d/30d logic
        old_stamp = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat(timespec="seconds")
        old_prep = op_log.prepare_operation(
            self.root, command="close_with_cascade", interface="cli", actor="manual", owner_confirmed=True,
            target_kind="task", target_id="gc-old-task", summary={"action": "close_with_cascade"},
            entries=[{"rel_path": "Tasks/OldGC.md", "record_kind": "task", "record_id": "gc-old-task",
                      "action": "update", "before_bytes": b"old-b", "after_bytes": b"old-a", "paired_path": None}],
        )
        op_log.commit_operation(self.root, old_prep["opId"], committed_at=old_stamp)
        with op_log_db.write_tx(self.root) as (conn, _, _):
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("UPDATE drafts SET updated_at=? WHERE draft_id=?", (old_stamp, d_abort["draftId"]))
            conn.execute(
                "UPDATE drafts SET updated_at=? WHERE draft_id=?",
                ((datetime.now(timezone.utc) - timedelta(days=15)).isoformat(timespec="seconds"), d_active["draftId"]),
            )

        gc_plan = op_log.plan_gc(self.root, keep_count=0, keep_days=30, max_operations=1)
        self.assertIn(old_prep["opId"], gc_plan["pruneOpIds"])
        op_log.apply_gc(self.root, apply_revision=gc_plan["previewRevision"], keep_count=0, keep_days=30, max_operations=1)
        with self.assertRaises(op_log.OpLogIntegrityError):
            draft_store.read_blob(self.root, op_log_db.sha256_bytes(b"old-a"))
        self.assertGreater(len(draft_store.read_blob(self.root, active_sha)), 0)
        self.assertTrue(vault_api.validate_draft(self.root, d_active["draftId"], 1, persist=False)["ok"])

        future_now = datetime.now(timezone.utc) + timedelta(days=20)
        prune_prev = draft_store.prune_drafts(self.root, older_than_days=14, stale_reminder_days=30, now=future_now)
        self.assertIn(d_abort["draftId"], prune_prev["candidateDraftIds"])
        self.assertNotIn(d_active["draftId"], prune_prev["candidateDraftIds"])
        self.assertTrue(any(r["draftId"] == d_active["draftId"] and r["ageDays"] >= 35 for r in prune_prev["staleReminders"]))
        prune_done = draft_store.prune_drafts(
            self.root, older_than_days=14, stale_reminder_days=30,
            apply_revision=prune_prev["previewRevision"], now=future_now,
        )
        self.assertTrue(prune_done["applied"])
        self.assertIsNone(draft_store.get_draft(self.root, d_abort["draftId"]))
        self.assertIsNotNone(draft_store.get_draft(self.root, d_active["draftId"]))

    def test_synthetic_three_directions_vault_weekly_review_draft_flow(self) -> None:
        syn_root = working_vault.generate(self.base / "synthetic")
        syn_plan_svc = Planning(syn_root)
        syn_cycles = Cycles(syn_root)
        dirs = {r["title"]: r["id"] for _, r in storage.iter_records(syn_root) if r["type"] == "direction"}
        self.assertGreaterEqual(len(dirs), 3)
        tasks = [
            syn_plan_svc.create_task("Сверка макета", direction=dirs["Городская типография"], due="2026-11-20"),
            syn_plan_svc.create_task("Проверить полку", direction=dirs["Дом и сад"], due="2026-11-21"),
            syn_plan_svc.create_task("Отобрать запись", direction=dirs["Полевые записи"], due="2026-11-22"),
        ]
        plan = syn_plan_svc.create_plan("Синтетический цикл")
        for t in tasks:
            syn_plan_svc.add_task(plan["id"], t["id"])
        stamp = datetime(2026, 11, 23, 10, tzinfo=timezone.utc)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return stamp.astimezone(tz)

        with patch("second_brain.planning.cycles.datetime", Clock):
            syn_cycles.close(plan["id"], syn_cycles.preview(plan["id"])["revision"])

        draft = vault_api.create_draft(syn_root, scenario="weekly-review", intent="Синтетический обзор")
        staged = vault_api.stage_weekly_review_draft(syn_root, plan["id"], draft_id=draft["draftId"], generation=0)
        self.assertTrue(staged["staged"])
        val = vault_api.validate_draft(syn_root, draft["draftId"], 1, persist=True)
        self.assertTrue(val["ok"])
        diff = vault_api.diff_draft(syn_root, draft["draftId"], personal=True, session_scope="syn-web")
        committed = vault_api.commit_draft(
            syn_root, draft["draftId"], review_revision=diff["reviewRevision"],
            request_id="syn-commit-1", owner_session="syn-web", interface="web", actor="manual",
        )
        self.assertTrue(committed["committed"])
        report_text = (syn_root / committed["path"]).read_text(encoding="utf-8")
        for d_name in ("Городская типография", "Дом и сад", "Полевые записи"):
            self.assertIn(d_name, report_text)
        checked = vault_api.check_vault(syn_root)
        self.assertEqual(checked["status"], "ok")


if __name__ == "__main__":
    unittest.main()
