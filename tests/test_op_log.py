from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.catalog import manifest as catalog_manifest
from second_brain.core import op_log, state_store, storage
from second_brain.search import search_index
from second_brain.vault.api import Workspace, check_vault


class OpLogUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault = storage.initialize(self.base / "vault")
        self.state_home = self.base / "state_home"

    def _entry(self, rel_path: str, before: bytes | None, after: bytes | None, action: str = "update") -> dict:
        return {
            "rel_path": rel_path,
            "record_kind": "task",
            "record_id": "t-1",
            "action": action,
            "before_bytes": before,
            "after_bytes": after,
            "paired_path": None,
        }

    def test_resolve_path_safety_rejects_vault_cloud_cache_and_symlinks(self) -> None:
        # Reject inside vault
        with self.assertRaises(op_log.OpLogPathError):
            op_log.resolve_op_log_db_path(self.vault, state_home=self.vault / "ops_state")

        # Reject cloud sync folders (both explicit state_home and env)
        for cloud in ("Dropbox", "Google Drive", "iCloud Drive", "OneDrive", "Yandex.Disk", "Mobile Documents", "Syncthing"):
            with self.subTest(cloud=cloud), self.assertRaises(op_log.OpLogPathError):
                op_log.resolve_op_log_db_path(self.vault, state_home=self.base / cloud / "ops")

        # Reject cache dir via env / default, while explicit state_home allows isolated test dirs
        env_cache = self.base / "cache" / "ops"
        with patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(env_cache)}):
            with self.assertRaises(op_log.OpLogPathError):
                op_log.resolve_op_log_db_path(self.vault)
        ok_explicit = op_log.resolve_op_log_db_path(self.vault, state_home=env_cache)
        self.assertEqual(ok_explicit.name, "operations.sqlite3")

        # Reject symlink on any component
        real_dir = self.base / "real_ops"
        real_dir.mkdir(parents=True, exist_ok=True)
        sym_home = self.base / "sym_home"
        sym_home.symlink_to(real_dir)
        with self.assertRaises(op_log.OpLogPathError):
            op_log.resolve_op_log_db_path(self.vault, state_home=sym_home)

        # Reject relative SECOND_BRAIN_STATE_HOME
        with patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": "relative/ops"}):
            with self.assertRaises(op_log.OpLogPathError):
                op_log.resolve_op_log_db_path(self.vault)

    def test_permissions_lazy_creation_and_corrupt_db_rejection(self) -> None:
        # Reading absent DB returns empty without creating directories or DB
        empty = op_log.list_operations(self.vault, state_home=self.state_home)
        self.assertEqual(empty["items"], [])
        self.assertEqual(empty["total"], 0)
        self.assertIsNone(op_log.get_operation(self.vault, "missing", state_home=self.state_home))
        self.assertIsNone(op_log.check_request(self.vault, "close_with_cascade", "r1", "fp1", state_home=self.state_home))
        self.assertEqual(op_log.plan_gc(self.vault, state_home=self.state_home)["totalOperations"], 0)
        self.assertFalse(op_log.detach_database(self.vault, state_home=self.state_home)["exists"])
        self.assertFalse(self.state_home.exists())

        # First write lazily creates DB with 0700 dirs and 0600 file
        prep = op_log.prepare_operation(
            self.vault,
            command="close_with_cascade",
            interface="cli",
            actor="manual",
            owner_confirmed=True,
            target_kind="task",
            target_id="t-1",
            summary={"action": "close_with_cascade"},
            entries=[self._entry("Tasks/T1.md", b"before", b"after")],
            state_home=self.state_home,
        )
        db_path = op_log.resolve_op_log_db_path(self.vault, state_home=self.state_home)
        self.assertTrue(db_path.is_file())
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(db_path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(db_path.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(self.state_home.stat().st_mode), 0o700)

        # Corrupt / 0-byte DB raises OpLogCorruptError rather than silently recreating
        db_path.write_bytes(b"")
        with self.assertRaises(op_log.OpLogCorruptError):
            op_log.list_operations(self.vault, state_home=self.state_home)
        db_path.write_bytes(b"corrupt bytes")
        with self.assertRaises((op_log.OpLogCorruptError, sqlite3.Error)):
            op_log.prepare_operation(
                self.vault,
                command="close_with_cascade",
                interface="cli",
                actor="manual",
                owner_confirmed=True,
                target_kind="task",
                target_id="t-1",
                summary={"action": "close_with_cascade"},
                entries=[self._entry("Tasks/T1.md", b"before", b"after")],
                state_home=self.state_home,
            )
        self.assertEqual(db_path.read_bytes(), b"corrupt bytes")
        self.assertTrue(prep["opId"])

    def test_sqlite_pragmas_readback_and_concurrent_readers(self) -> None:
        prep = op_log.prepare_operation(
            self.vault,
            command="close_with_cascade",
            interface="python",
            actor="manual",
            owner_confirmed=True,
            target_kind="task",
            target_id="t-1",
            summary={"action": "close_with_cascade"},
            entries=[self._entry("Tasks/T1.md", b"a", b"b")],
            state_home=self.state_home,
        )
        op_log.commit_operation(self.vault, prep["opId"], state_home=self.state_home)
        db_path = op_log.resolve_op_log_db_path(self.vault, state_home=self.state_home)
        binding, _, _ = op_log.compute_directory_binding(self.vault)

        with patch("second_brain.core.op_log.sqlite3.connect", wraps=sqlite3.connect) as mock_connect:
            conn = op_log.connect_op_log(db_path, readonly=False, expected_binding=binding)
            try:
                self.assertGreaterEqual(mock_connect.call_args.kwargs.get("timeout", 0), 15.0)
                self.assertGreaterEqual(conn.execute("PRAGMA busy_timeout;").fetchone()[0], 15000)
                self.assertEqual(conn.execute("PRAGMA foreign_keys;").fetchone()[0], 1)
                self.assertEqual(str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower(), "delete")
                self.assertEqual(int(conn.execute("PRAGMA synchronous;").fetchone()[0]), 3)
            finally:
                conn.close()

        # Concurrent writes + reads under busy_timeout
        def write_one(i: int) -> str:
            p = op_log.prepare_operation(
                self.vault,
                command="close_with_cascade",
                interface="python",
                actor="manual",
                owner_confirmed=True,
                target_kind="task",
                target_id=f"t-{i}",
                summary={"action": "close_with_cascade"},
                entries=[self._entry(f"Tasks/T-{i}.md", b"b", f"a-{i}".encode())],
                state_home=self.state_home,
            )
            op_log.commit_operation(self.vault, p["opId"], state_home=self.state_home)
            return p["opId"]

        with ThreadPoolExecutor(6) as pool:
            futs = [pool.submit(write_one, i) for i in range(6)]
            rfuts = [pool.submit(op_log.list_operations, self.vault, state_home=self.state_home) for _ in range(6)]
            ids = [f.result() for f in futs]
            reads = [r.result() for r in rfuts]
        self.assertEqual(len(set(ids)), 6)
        self.assertTrue(all(r["total"] >= 1 for r in reads))

    def test_directory_binding_mismatch_and_ops_detach(self) -> None:
        prep = op_log.prepare_operation(
            self.vault,
            command="close_with_cascade",
            interface="cli",
            actor="manual",
            owner_confirmed=True,
            target_kind="task",
            target_id="t-1",
            summary={"action": "close_with_cascade"},
            entries=[self._entry("Tasks/T1.md", b"a", b"b")],
            state_home=self.state_home,
        )
        op_log.commit_operation(self.vault, prep["opId"], state_home=self.state_home)
        db_path = op_log.resolve_op_log_db_path(self.vault, state_home=self.state_home)

        # Simulate backup restore into same path with a new inode -> binding changes, instance_key stays same
        backup_vault = self.base / "vault_backup_copy"
        shutil.copytree(self.vault, backup_vault)
        shutil.rmtree(self.vault)
        backup_vault.rename(self.vault)

        # New binding mismatches stored binding in DB
        with self.assertRaises(op_log.OpLogBindingError):
            op_log.prepare_operation(
                self.vault,
                command="close_with_cascade",
                interface="cli",
                actor="manual",
                owner_confirmed=True,
                target_kind="task",
                target_id="t-2",
                summary={"action": "close_with_cascade"},
                entries=[self._entry("Tasks/T2.md", b"x", b"y")],
                state_home=self.state_home,
            )

        listed = op_log.list_operations(self.vault, state_home=self.state_home, allow_binding_mismatch=True)
        self.assertTrue(listed["bindingMismatch"])
        self.assertEqual(listed["total"], 1)

        preview = op_log.detach_database(self.vault, state_home=self.state_home, apply=False)
        self.assertTrue(preview["exists"])
        self.assertTrue(preview["bindingMismatch"])
        self.assertFalse(preview["detached"])
        self.assertTrue(db_path.is_file())

        detached = op_log.detach_database(self.vault, state_home=self.state_home, apply=True)
        self.assertTrue(detached["detached"])
        archived = Path(detached["archivedPath"])
        self.assertTrue(archived.is_file())
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(archived.stat().st_mode), 0o600)
        self.assertFalse(db_path.exists())
        # Old history preserved in archived file, and new vault can start clean history
        self.assertEqual(op_log.list_operations(self.vault, state_home=self.state_home)["total"], 0)
        prep2 = op_log.prepare_operation(
            self.vault,
            command="close_with_cascade",
            interface="cli",
            actor="manual",
            owner_confirmed=True,
            target_kind="task",
            target_id="t-2",
            summary={"action": "close_with_cascade"},
            entries=[self._entry("Tasks/T2.md", b"x", b"y")],
            state_home=self.state_home,
        )
        self.assertEqual(prep2["status"], "PREPARED")

    def test_schema_constraints_blob_sha256_verification_and_requests_idempotency(self) -> None:
        # Duplicate rel_path in one operation rejected (UNIQUE(op_id, rel_path))
        with self.assertRaises(op_log.OpLogConflictError):
            op_log.prepare_operation(
                self.vault,
                command="close_with_cascade",
                interface="cli",
                actor="manual",
                owner_confirmed=True,
                target_kind="task",
                target_id="t-1",
                summary={"action": "close_with_cascade"},
                entries=[
                    self._entry("Tasks/T1.md", b"a", b"b"),
                    self._entry("Tasks/T1.md", b"a", b"c"),
                ],
                state_home=self.state_home,
            )

        prep = op_log.prepare_operation(
            self.vault,
            command="close_with_cascade",
            interface="cli",
            actor="manual",
            owner_confirmed=True,
            target_kind="task",
            target_id="t-1",
            summary={"action": "close_with_cascade"},
            entries=[self._entry("Tasks/T1.md", b"before-bytes", b"after-bytes")],
            state_home=self.state_home,
        )
        t0 = "2026-12-20T10:00:00+00:00"
        committed = op_log.commit_operation(
            self.vault,
            prep["opId"],
            scope="close_with_cascade",
            request_id="req-90d",
            request_fingerprint="fp-abc",
            receipt={"opId": prep["opId"], "ok": True},
            committed_at=t0,
            state_home=self.state_home,
        )
        # replay_until >= 90 days
        delta = datetime.fromisoformat(committed["replayUntil"]) - datetime.fromisoformat(committed["committedAt"])
        self.assertGreaterEqual(delta, timedelta(days=90))

        # Request replay vs changed-payload conflict
        hit = op_log.check_request(self.vault, "close_with_cascade", "req-90d", "fp-abc", state_home=self.state_home)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["outcome"], "COMMITTED")
        with self.assertRaises(op_log.OpLogConflictError):
            op_log.check_request(self.vault, "close_with_cascade", "req-90d", "fp-different", state_home=self.state_home)

        # Reject < 90 days replay_days
        prep_short = op_log.prepare_operation(
            self.vault,
            command="close_with_cascade",
            interface="cli",
            actor="manual",
            owner_confirmed=True,
            target_kind="task",
            target_id="t-2",
            summary={"action": "close_with_cascade"},
            entries=[self._entry("Tasks/T2.md", b"x", b"y")],
            state_home=self.state_home,
        )
        with self.assertRaises(ValueError):
            op_log.commit_operation(self.vault, prep_short["opId"], request_id="r2", replay_days=10, state_home=self.state_home)

        # DB CHECK constraint rejects invalid status like 'UNDONE'
        db_path = op_log.resolve_op_log_db_path(self.vault, state_home=self.state_home)
        raw_conn = sqlite3.connect(db_path)
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                raw_conn.execute("UPDATE operations SET status = 'UNDONE' WHERE op_id = ?", (prep["opId"],))
            # Tamper blob bytes -> read_blob_verified & _store_blob_in_tx both fail with OpLogIntegrityError
            b_sha = op_log._sha256_bytes(b"before-bytes")
            raw_conn.execute("UPDATE blobs SET content = ? WHERE sha256 = ?", (b"tampered!!!!", b_sha))
            raw_conn.commit()
            with self.assertRaises(op_log.OpLogIntegrityError):
                op_log.read_blob_verified(raw_conn, b_sha)
        finally:
            raw_conn.close()

        with self.assertRaises(op_log.OpLogIntegrityError):
            op_log.prepare_operation(
                self.vault,
                command="close_with_cascade",
                interface="cli",
                actor="manual",
                owner_confirmed=True,
                target_kind="task",
                target_id="t-3",
                summary={"action": "close_with_cascade"},
                entries=[self._entry("Tasks/T3.md", b"before-bytes", b"new")],
                state_home=self.state_home,
            )

    def test_ops_gc_retention_protection_budget_crash_safety_and_index_rebuild(self) -> None:
        # Parameter validation: keep_count <= max_operations
        with self.assertRaises(ValueError):
            op_log.plan_gc(self.vault, keep_count=50, max_operations=10, state_home=self.state_home)

        # Create old ops (older than 30 days), recent ops, PREPARED, INCOMPLETE, and undo chain
        old_time = datetime.now(timezone.utc) - timedelta(days=45)
        recent_time = datetime.now(timezone.utc) - timedelta(days=5)
        old_ids: list[str] = []
        for i in range(4):
            p = op_log.prepare_operation(
                self.vault,
                command="close_with_cascade",
                interface="cli",
                actor="manual",
                owner_confirmed=True,
                target_kind="task",
                target_id=f"old-{i}",
                summary={"action": "close_with_cascade"},
                entries=[self._entry(f"Tasks/Old{i}.md", f"old-before-{i}".encode() * 20, f"old-after-{i}".encode() * 20)],
                state_home=self.state_home,
            )
            op_log.commit_operation(
                self.vault,
                p["opId"],
                scope="close_with_cascade",
                request_id=f"req-old-{i}",
                request_fingerprint=f"fp-{i}",
                committed_at=old_time.isoformat(timespec="seconds"),
                state_home=self.state_home,
            )
            old_ids.append(p["opId"])

        # Make old_ids[1] undone by a recent ops.undo -> undo chain protects old_ids[1]!
        undo_p = op_log.prepare_operation(
            self.vault,
            command="ops.undo",
            interface="cli",
            actor="manual",
            owner_confirmed=True,
            target_kind="task",
            target_id="old-1",
            undoes_op_id=old_ids[1],
            summary={"action": "ops.undo"},
            entries=[self._entry("Tasks/Old1.md", b"old-after-1", b"old-before-1")],
            state_home=self.state_home,
        )
        op_log.commit_operation(
            self.vault,
            undo_p["opId"],
            committed_at=recent_time.isoformat(timespec="seconds"),
            state_home=self.state_home,
        )

        # Add one PREPARED and one INCOMPLETE op (both always protected)
        prep_keep = op_log.prepare_operation(
            self.vault,
            command="close_with_cascade",
            interface="cli",
            actor="manual",
            owner_confirmed=True,
            target_kind="task",
            target_id="prep-keep",
            summary={"action": "close_with_cascade"},
            entries=[self._entry("Tasks/Prep.md", b"p1", b"p2")],
            state_home=self.state_home,
        )
        inc_keep = op_log.prepare_operation(
            self.vault,
            command="close_with_cascade",
            interface="cli",
            actor="manual",
            owner_confirmed=True,
            target_kind="task",
            target_id="inc-keep",
            summary={"action": "close_with_cascade"},
            entries=[self._entry("Tasks/Inc.md", b"i1", b"i2")],
            state_home=self.state_home,
        )
        op_log.mark_incomplete(self.vault, inc_keep["opId"], state_home=self.state_home)

        # Plan GC with keep_count=1, keep_days=30, max_operations=4: old_ids[0], old_ids[2] can be pruned;
        # old_ids[1] (chain), undo_p (recent), prep_keep, inc_keep are protected!
        plan = op_log.plan_gc(self.vault, keep_count=1, keep_days=30, max_operations=4, state_home=self.state_home)
        self.assertGreaterEqual(plan["pruneCount"], 2)
        self.assertNotIn(old_ids[1], plan["pruneOpIds"])
        self.assertNotIn(prep_keep["opId"], plan["pruneOpIds"])
        self.assertNotIn(inc_keep["opId"], plan["pruneOpIds"])
        self.assertGreater(plan["freedLogicalBytes"], 0)

        # Budget exceeded when max_operations is below protectedCount
        tight = op_log.plan_gc(self.vault, keep_count=1, keep_days=30, max_operations=1, state_home=self.state_home)
        self.assertTrue(tight["budgetExceeded"])

        # Simulate interrupted GC before commit -> rollback leaves all ops and blobs intact
        with patch("second_brain.core.op_log._compute_gc_plan", return_value=plan):
            with patch.object(op_log, "_json_dumps", side_effect=RuntimeError("crash during gc")):
                with self.assertRaises(RuntimeError):
                    op_log.apply_gc(
                        self.vault, apply_revision=plan["previewRevision"],
                        keep_count=1, keep_days=30, max_operations=4, state_home=self.state_home,
                    )
        self.assertEqual(op_log.list_operations(self.vault, state_home=self.state_home)["total"], 7)

        # Real GC apply -> prunes old ops, marks requests history_expired, reports freedDiskBytes
        applied = op_log.apply_gc(
            self.vault,
            apply_revision=plan["previewRevision"],
            keep_count=1,
            keep_days=30,
            max_operations=4,
            vacuum=True,
            state_home=self.state_home,
        )
        self.assertIn("freedDiskBytes", applied)
        self.assertEqual(applied["pruneCount"], plan["pruneCount"])
        # Pruned request still matches idempotency with historyExpired=True (within 90 days)
        pruned_req = op_log.check_request(self.vault, "close_with_cascade", "req-old-0", "fp-0", state_home=self.state_home)
        self.assertIsNotNone(pruned_req)
        self.assertTrue(pruned_req["historyExpired"])
        self.assertEqual(pruned_req["outcome"], "history_expired")

        # Rebuilding search index does NOT erase or alter local op_log history
        before_ops = op_log.list_operations(self.vault, state_home=self.state_home)
        search_index.rebuild(self.vault)
        after_ops = op_log.list_operations(self.vault, state_home=self.state_home)
        self.assertEqual(before_ops, after_ops)

    def test_op_receipts_format_and_exclusion_across_subsystems(self) -> None:
        nonce = op_log.generate_nonce()
        rpath = op_log.receipt_path(self.vault, nonce)
        rbytes = op_log.receipt_bytes(nonce)
        parsed = json.loads(rbytes.decode("utf-8"))
        self.assertEqual(parsed, {"schema_version": 1, "nonce": nonce})
        self.assertEqual(op_log.parse_receipt_bytes(rbytes, expected_nonce=nonce), nonce)
        # Reject extra keys or bad nonce
        with self.assertRaises(op_log.OpLogIntegrityError):
            op_log.parse_receipt_bytes(json.dumps({"schema_version": 1, "nonce": nonce, "opId": "x"}).encode("utf-8"))

        rpath.parent.mkdir(parents=True, exist_ok=True)
        rpath.write_bytes(rbytes)

        # Excluded from state_store.iter_state_files, Workspace.overview, catalog.manifest, search_index, and state_sync card checks
        self.assertEqual(list(state_store.iter_state_files(self.vault)), [])
        overview = Workspace(self.vault).overview()
        self.assertNotIn("op_receipts", json.dumps(overview, ensure_ascii=False))
        man = catalog_manifest.manifest(self.vault)
        self.assertFalse(any("op_receipts" in str(p) for p in getattr(man, "state_files", ())))
        search_index.rebuild(self.vault)
        # Foreign receipt yields op_log.foreign_receipt warning (status="ok", not state.structure)
        checked = check_vault(self.vault)
        self.assertEqual(checked["status"], "ok")
        self.assertEqual([w["code"] for w in checked.get("warnings", [])], ["op_log.foreign_receipt"])

    def test_gc_prunes_unprotected_undo_pair_without_fk_error_and_concurrent_1w_4r_stress(self) -> None:
        old_time = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat(timespec="seconds")
        op1 = op_log.prepare_operation(
            self.vault, command="close_with_cascade", interface="cli", actor="manual", owner_confirmed=True,
            target_kind="task", target_id="pair-1", summary={"action": "close_with_cascade"},
            entries=[self._entry("Tasks/Pair1.md", b"b1", b"a1")], state_home=self.state_home,
        )
        op_log.commit_operation(self.vault, op1["opId"], committed_at=old_time, state_home=self.state_home)
        op2 = op_log.prepare_operation(
            self.vault, command="ops.undo", interface="cli", actor="manual", owner_confirmed=True,
            target_kind="task", target_id="pair-1", undoes_op_id=op1["opId"], summary={"action": "ops.undo"},
            entries=[self._entry("Tasks/Pair1.md", b"a1", b"b1")], state_home=self.state_home,
        )
        op_log.commit_operation(self.vault, op2["opId"], committed_at=old_time, state_home=self.state_home)
        op_keep = op_log.prepare_operation(
            self.vault, command="close_with_cascade", interface="cli", actor="manual", owner_confirmed=True,
            target_kind="task", target_id="pair-keep", summary={"action": "close_with_cascade"},
            entries=[self._entry("Tasks/Keep.md", b"kb", b"ka")], state_home=self.state_home,
        )
        op_log.commit_operation(self.vault, op_keep["opId"], state_home=self.state_home)

        plan = op_log.plan_gc(self.vault, keep_count=1, keep_days=30, max_operations=1, state_home=self.state_home)
        self.assertEqual(set(plan["pruneOpIds"]), {op1["opId"], op2["opId"]})
        applied = op_log.apply_gc(
            self.vault, apply_revision=plan["previewRevision"],
            keep_count=1, keep_days=30, max_operations=1, state_home=self.state_home,
        )
        self.assertEqual(applied["pruneCount"], 2)
        self.assertEqual(op_log.list_operations(self.vault, state_home=self.state_home)["total"], 1)

        # 1W + 4R concurrent stress confirming PRAGMA query_only = ON prevents disk I/O error
        def writer() -> list[str]:
            out: list[str] = []
            for i in range(12):
                p = op_log.prepare_operation(
                    self.vault, command="close_with_cascade", interface="python", actor="manual", owner_confirmed=True,
                    target_kind="task", target_id=f"s-{i}", summary={"action": "close_with_cascade"},
                    entries=[self._entry(f"Tasks/Stress-{i}.md", b"0", f"{i}".encode())], state_home=self.state_home,
                )
                op_log.commit_operation(self.vault, p["opId"], state_home=self.state_home)
                out.append(p["opId"])
            return out

        def reader() -> int:
            for _ in range(20):
                res = op_log.list_operations(self.vault, state_home=self.state_home)
                self.assertGreaterEqual(res["total"], 1)
            return 20

        with ThreadPoolExecutor(5) as pool:
            wf = pool.submit(writer)
            rfs = [pool.submit(reader) for _ in range(4)]
            self.assertEqual(len(wf.result()), 12)
            self.assertEqual([rf.result() for rf in rfs], [20, 20, 20, 20])


if __name__ == "__main__":
    unittest.main()
