from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import op_log, op_log_db, storage
from second_brain.inbox import api as inbox_api
from second_brain.inbox import inbox_activity
from second_brain.vault import api as vault_api


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class InboxDraftUndoTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = storage.initialize(self.base / "vault")
        self.state_home = self.base / "state_home"
        env_patch = patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(self.state_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

        self.dir_it = storage.read_record(storage.create(self.root, "direction", "ИТ-проекты"))["id"]
        inbox_api.Routing(self.root).set_rule(self.dir_it, "События проектов.", project_fields=["event", "summary"])
        self.proj_path = storage.create(self.root, "project", "Биллинг Q4", direction=self.dir_it)
        self.proj = storage.read_record(self.proj_path)
        self.proj_state_path = self.root / f"Settings/State/projects/{self.proj['id']}.json"

    def _stage_and_commit_inbox_draft(self, filename: str = "meeting.md", *, request_id: str = "ib-commit-1") -> tuple[str, Path, bytes, str]:
        lines = [
            "# Встреча по биллингу",
            "2026-10-12 — вводный контекст.",
            "2026-10-12 — «Биллинг Q4»: перевели биллинг на новый узел.",
            "2026-10-13 — проверить отчёт по нагрузке.",
        ]
        note = self.root / "Inbox" / filename
        raw_note = ("\n".join(lines) + "\n").encode("utf-8")
        note.write_bytes(raw_note)
        digest = _sha256(raw_note)

        draft = vault_api.create_draft(self.root, scenario="inbox_batch", intent="Undo test")
        did = draft["draftId"]
        stamp = datetime(2026, 10, 12, 9, 0, tzinfo=timezone.utc)

        with patch.object(inbox_activity, "_folder_dates", return_value={note: stamp}):
            w1 = vault_api.prepare_inbox_draft_chunk(self.root, draft_id=did, generation=0, path=f"Inbox/{filename}", window_size=2)
            vault_api.apply_inbox_draft_chunk(
                self.root, draft_id=did, generation=0, chunk_id=w1["chunkId"],
                actions=[{"kind": "context", "lines": [1, 2]}],
            )
            w2 = vault_api.prepare_inbox_draft_chunk(self.root, draft_id=did, generation=1, path=f"Inbox/{filename}", window_size=2)
            p_code = next(p["code"] for p in w2["projects"] if p["title"] == "Биллинг Q4")
            vault_api.apply_inbox_draft_chunk(
                self.root, draft_id=did, generation=1, chunk_id=w2["chunkId"],
                actions=[
                    {"kind": "project_event", "target": p_code, "line": 3, "anchor": "перевели биллинг",
                     "date": "2026-10-12", "text": "Перевели биллинг на новый узел."},
                    {"kind": "context", "line": 4, "anchor": "проверить отчёт"},
                ],
            )
        val = vault_api.validate_draft(self.root, did, 2, persist=True, personal=True, session_scope="own-1")
        self.assertTrue(val["ok"])
        committed = vault_api.commit_draft(
            self.root, did, review_revision=val["reviewRevision"],
            request_id=request_id, owner_session="own-1", interface="web", actor="manual",
        )
        self.assertTrue(committed["committed"])
        return committed["opId"], note, raw_note, digest

    def test_originals_blob_exemption_gc_and_full_undo_and_undo_of_undo(self) -> None:
        proj_before = self.proj_path.read_bytes()
        state_before = self.proj_state_path.read_bytes() if self.proj_state_path.exists() else None

        op_id, note_path, raw_note, digest = self._stage_and_commit_inbox_draft("sync_undo.md")
        orig_path = self.root / f"Sources/Originals/{digest}.md"
        arch_path = self.root / "Archive/Inbox/sync_undo.md"
        arr_path = self.root / f"Sources/Arrivals/{digest}.md"
        proc_path = self.root / f"Sources/Processed/{digest}.md"
        rec_path = self.root / f"Settings/State/receipts/{digest}.json"
        hist_files = list((self.root / "Settings/State/history_links").glob("*.json"))

        self.assertFalse(note_path.exists())
        self.assertTrue(orig_path.is_file() and arch_path.is_file() and arr_path.is_file() and proc_path.is_file() and rec_path.is_file())
        self.assertTrue(hist_files)
        self.assertIn("appliedInboxEvents", self.proj_state_path.read_text(encoding="utf-8"))

        # Verify Sources/Originals/<sha> bytes are NOT duplicated in op_log blobs table
        db_path = op_log_db.resolve_op_log_db_path(self.root)
        with closing(sqlite3.connect(db_path)) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM blobs WHERE sha256=?", (digest,)).fetchone())

        # Undo preview + apply
        u_prev = vault_api.ops_undo(self.root, op_id, personal=True)
        self.assertTrue(u_prev["canUndo"])
        self.assertTrue(u_prev["originalPreserved"])
        self.assertEqual(u_prev["preservedOriginals"], [f"Sources/Originals/{digest}.md"])

        u_app = vault_api.ops_undo(
            self.root, op_id, apply_revision=u_prev["previewRevision"], request_id="undo-ib-1",
            personal=True, interface="web", actor="manual", owner_confirmed=True,
        )
        self.assertTrue(u_app["undone"])
        self.assertTrue(u_app["originalPreserved"])
        self.assertEqual(u_app["preservedOriginals"], [f"Sources/Originals/{digest}.md"])

        # All side effects reverted, Inbox restored, Originals preserved, 0 state.orphan in check_vault
        self.assertEqual(note_path.read_bytes(), raw_note)
        self.assertEqual(self.proj_path.read_bytes(), proj_before)
        if state_before is None:
            self.assertFalse(self.proj_state_path.exists())
        else:
            self.assertEqual(self.proj_state_path.read_bytes(), state_before)
        for removed in (arch_path, arr_path, proc_path, rec_path, *hist_files):
            self.assertFalse(removed.exists(), f"{removed} should be deleted on undo")
        self.assertTrue(orig_path.is_file())
        self.assertEqual(orig_path.read_bytes(), raw_note)

        checked = vault_api.check_vault(self.root)
        self.assertEqual(checked["status"], "ok")
        self.assertEqual(checked.get("warnings", []), [])
        self.assertEqual(checked["issues"]["total"], 0)
        self.assertNotIn("state.orphan", json.dumps(checked, ensure_ascii=False))

        # Undo-of-undo re-applies cleanly and preserves originalPreserved=True
        u2_prev = vault_api.ops_undo(self.root, u_app["opId"], personal=True)
        self.assertTrue(u2_prev["canUndo"])
        self.assertTrue(u2_prev["originalPreserved"])
        u2_app = vault_api.ops_undo(
            self.root, u_app["opId"], apply_revision=u2_prev["previewRevision"], request_id="undo-ib-2",
            personal=True, interface="web", actor="manual", owner_confirmed=True,
        )
        self.assertTrue(u2_app["undone"])
        self.assertTrue(u2_app["originalPreserved"])
        self.assertFalse(note_path.exists())
        self.assertTrue(orig_path.is_file() and arch_path.is_file() and arr_path.is_file() and proc_path.is_file() and rec_path.is_file())
        self.assertEqual(vault_api.check_vault(self.root)["status"], "ok")

        # apply_gc never duplicates or retains exempt original digest in blobs
        old_stamp = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat(timespec="seconds")
        old_prep = op_log.prepare_operation(
            self.root, command="close_with_cascade", interface="cli", actor="manual", owner_confirmed=True,
            target_kind="task", target_id="gc-t", summary={"action": "close_with_cascade"},
            entries=[{"rel_path": "Tasks/GC.md", "record_kind": "task", "record_id": "gc-t",
                      "action": "update", "before_bytes": b"1", "after_bytes": b"2", "paired_path": None}],
        )
        op_log.commit_operation(self.root, old_prep["opId"], committed_at=old_stamp)
        gc_plan = op_log.plan_gc(self.root, keep_count=0, keep_days=30, max_operations=1)
        op_log.apply_gc(self.root, apply_revision=gc_plan["previewRevision"], keep_count=0, keep_days=30, max_operations=1)
        with closing(sqlite3.connect(db_path)) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM blobs WHERE sha256=?", (digest,)).fetchone())

    def test_missing_or_altered_original_blocks_undo_with_conflict(self) -> None:
        op_id, _, raw_note, digest = self._stage_and_commit_inbox_draft("corrupt_orig.md", request_id="ib-commit-2")
        orig_path = self.root / f"Sources/Originals/{digest}.md"

        # 1. Altered original -> original_digest_mismatch
        orig_path.write_bytes(b"tampered content\n")
        prev_alt = vault_api.ops_undo(self.root, op_id, personal=True)
        self.assertFalse(prev_alt["canUndo"])
        self.assertFalse(prev_alt["originalPreserved"])
        self.assertTrue(any(c["code"] == "original_digest_mismatch" for c in prev_alt["conflicts"]))
        with self.assertRaises(storage.ConflictError):
            vault_api.ops_undo(
                self.root, op_id, apply_revision=prev_alt["previewRevision"], request_id="undo-fail-1",
                personal=True, interface="web", actor="manual", owner_confirmed=True,
            )

        # 2. Missing original -> original_missing
        orig_path.unlink()
        prev_miss = vault_api.ops_undo(self.root, op_id, personal=True)
        self.assertFalse(prev_miss["canUndo"])
        self.assertFalse(prev_miss["originalPreserved"])
        self.assertTrue(any(c["code"] == "original_missing" for c in prev_miss["conflicts"]))
        with self.assertRaises(storage.ConflictError):
            vault_api.ops_undo(
                self.root, op_id, apply_revision=prev_miss["previewRevision"], request_id="undo-fail-2",
                personal=True, interface="web", actor="manual", owner_confirmed=True,
            )
        # Restore original to leave clean state
        orig_path.write_bytes(raw_note)
        self.assertTrue(vault_api.ops_undo(self.root, op_id, personal=True)["canUndo"])

    def test_legacy_entries_blob_fk_migrates_cleanly_on_writable_open(self) -> None:
        # Build a legacy operations.sqlite3 whose entries table has REFERENCES blobs(sha256)
        binding, rhash, ikey = op_log_db.compute_directory_binding(self.root)
        db_path = op_log_db.resolve_op_log_db_path(self.root)
        op_log_db.ensure_private_dirs(db_path)
        with closing(sqlite3.connect(db_path, isolation_level=None)) as conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("BEGIN IMMEDIATE;")
            for stmt in op_log_db.SCHEMA_STATEMENTS:
                if stmt.startswith("CREATE TABLE entries "):
                    stmt = (
                        "CREATE TABLE entries (entry_id INTEGER PRIMARY KEY AUTOINCREMENT, op_id TEXT NOT NULL REFERENCES operations(op_id) ON DELETE CASCADE,"
                        "seq INTEGER NOT NULL, rel_path TEXT NOT NULL, record_kind TEXT, record_id TEXT, action TEXT NOT NULL CHECK (action IN ('create','update','delete')),"
                        "before_sha TEXT REFERENCES blobs(sha256), after_sha TEXT REFERENCES blobs(sha256), paired_path TEXT,"
                        "private INTEGER NOT NULL DEFAULT 0 CHECK (private IN (0,1)), UNIQUE(op_id, rel_path), UNIQUE(op_id, seq))"
                    )
                conn.execute(stmt)
            conn.executemany(
                "INSERT INTO schema_meta (key, value) VALUES (?, ?)",
                [("schema_version", "1"), ("directory_binding", binding), ("vault_realpath_hash", rhash),
                 ("instance_id", ikey), ("created_at", op_log_db.utc_now())],
            )
            conn.execute("COMMIT;")
            fks_before = conn.execute("PRAGMA foreign_key_list(entries);").fetchall()
            self.assertTrue(any(str(r[2]) == "blobs" for r in fks_before))

        # Read-only open does not fail or migrate
        self.assertEqual(vault_api.ops_list(self.root)["total"], 0)
        with closing(sqlite3.connect(db_path)) as conn:
            fks_ro = conn.execute("PRAGMA foreign_key_list(entries);").fetchall()
            self.assertTrue(any(str(r[2]) == "blobs" for r in fks_ro))

        # First writable open migrates entries to drop blob FKs so skip_blob inbox_batch commit succeeds
        op_id, _, _, digest = self._stage_and_commit_inbox_draft("migrated.md", request_id="ib-migrated-1")
        with closing(sqlite3.connect(db_path)) as conn:
            fks_after = conn.execute("PRAGMA foreign_key_list(entries);").fetchall()
            self.assertFalse(any(str(r[2]) == "blobs" for r in fks_after))
            self.assertIsNone(conn.execute("SELECT 1 FROM blobs WHERE sha256=?", (digest,)).fetchone())
        self.assertTrue(vault_api.ops_undo(self.root, op_id, personal=True)["canUndo"])

    def test_committed_inbox_batch_diff_and_validate_succeed_after_blob_purge(self) -> None:
        _, _, _, digest = self._stage_and_commit_inbox_draft("committed_diff.md", request_id="ib-commit-diff-1")
        listed = vault_api.list_drafts(self.root, status="committed")
        self.assertEqual(listed["total"], 1)
        did = listed["items"][0]["draftId"]

        # Purge Sources/Originals/ SHA from blobs (also confirm apply_gc leaves it absent)
        db_path = op_log_db.resolve_op_log_db_path(self.root)
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute("DELETE FROM blobs WHERE sha256=?;", (digest,))
            conn.commit()
            self.assertIsNone(conn.execute("SELECT 1 FROM blobs WHERE sha256=?", (digest,)).fetchone())

        diff = vault_api.diff_draft(self.root, did, personal=True, session_scope="own-1")
        self.assertEqual(diff["draftId"], did)
        self.assertEqual(diff["status"], "committed")
        self.assertGreaterEqual(diff["diff"]["total"], 1)

        val = vault_api.validate_draft(self.root, did, diff["generation"], persist=False, personal=True, session_scope="own-1")
        self.assertEqual(val["draftId"], did)
        self.assertEqual(val["status"], "committed")
        self.assertIn("conflicts", val)


if __name__ == "__main__":
    unittest.main()
