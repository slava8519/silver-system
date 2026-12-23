from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples.inbox_vault import generate as generate_inbox_vault
from examples.working_vault import generate as generate_working_vault
from second_brain.core import state_store, storage
from second_brain.inbox.api import Batch, Capture, Inbox
from second_brain.okr.api import KeyResults
from second_brain.people.api import Teams
from second_brain.personalization import api as personalization
from second_brain.planning.api import Gantt, Planning
from second_brain.reports import api as reports
from second_brain.vault import check_snapshots, state_sync
from second_brain.vault.api import (
    archive_record,
    check_vault,
    overview_attention,
    rotate,
)

if __package__:
    from .cli_test_helpers import run_cli, run_cli_json
else:
    from cli_test_helpers import run_cli, run_cli_json


_CLEAN_SYNC = {
    "version": 1,
    "complete": True,
    "anomalies": 0,
    "conflicts": 0,
    "damaged": 0,
    "orphans": 0,
    "drift": 0,
    "uncertain": 0,
    "incompleteFields": [],
}


def _snapshot_tree(root: Path) -> dict[Path, tuple[bytes, int]]:
    return {
        p.relative_to(root): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in root.rglob("*")
        if p.is_file()
    }


def _create_archived_card_and_state(
    root: Path,
    *,
    md_rel: str,
    kind: str,
    entity_id: str,
    title: str,
    state_rel: str,
    extra_state: dict | None = None,
) -> tuple[Path, Path]:
    md_path = root / md_rel
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(
        f"---\ntype: {kind}\nschema_version: 1\nid: {entity_id}\ntitle: {title}\n---\n# {title}\n",
        encoding="utf-8",
    )
    st_path = root / state_rel
    st_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": 1, "kind": kind, "id": entity_id, **(extra_state or {})}
    st_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return md_path, st_path


class StateSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "vault"

    def test_clean_three_direction_synthetic_vaults_read_only(self) -> None:
        working = self.root / "working"
        generate_working_vault(working)
        before_working = _snapshot_tree(working)
        res_working = check_vault(working)
        self.assertEqual(res_working["status"], "ok", res_working)
        self.assertEqual(res_working["scope"], "vault")
        self.assertEqual(res_working["sync"], _CLEAN_SYNC)
        self.assertEqual(res_working["issues"]["total"], 0)
        self.assertEqual(_snapshot_tree(working), before_working)

        three_dir = self.root / "three_dir"
        generate_inbox_vault(three_dir, with_teams=True)
        before_three = _snapshot_tree(three_dir)
        res_three = check_vault(three_dir)
        self.assertEqual(res_three["status"], "ok", res_three)
        self.assertEqual(res_three["sync"], _CLEAN_SYNC)
        self.assertEqual(_snapshot_tree(three_dir), before_three)

    def test_archive_missing_task_and_truncated_json(self) -> None:
        storage.initialize(self.root)
        missing = self.root / "Archive/State/tasks/missing-task.json"
        missing.parent.mkdir(parents=True, exist_ok=True)
        missing.write_text(
            json.dumps({"schema_version": 1, "kind": "task", "id": "missing-task"}),
            encoding="utf-8",
        )
        res = check_vault(self.root)
        self.assertEqual(res["status"], "issues")
        self.assertEqual(res["sync"]["orphans"], 1)
        self.assertEqual(res["sync"]["anomalies"], 1)
        self.assertEqual([i["code"] for i in res["issues"]["items"]], ["state.orphan"])

        missing.write_text('{"schema_version": 1, "kind": "task"', encoding="utf-8")
        damaged = check_vault(self.root)
        self.assertEqual(damaged["status"], "issues")
        self.assertEqual(damaged["sync"]["damaged"], 1)
        self.assertEqual(damaged["sync"]["anomalies"], 1)
        self.assertEqual([i["code"] for i in damaged["issues"]["items"]], ["state.structure"])

    def test_independent_archive_numbering_and_id_ending_in_dash_2(self) -> None:
        storage.initialize(self.root)
        # Case 1: Имя (2).md paired with <id>-2.json
        _create_archived_card_and_state(
            self.root,
            md_rel="Archive/Tasks/Задача (2).md",
            kind="task",
            entity_id="task-alpha",
            title="Задача",
            state_rel="Archive/State/tasks/task-alpha-2.json",
        )
        # Case 2: real ID ending in -2 ("task-2") and collision copy "task-2-2.json"
        _create_archived_card_and_state(
            self.root,
            md_rel="Archive/Tasks/Вторая задача.md",
            kind="task",
            entity_id="task-2",
            title="Вторая задача",
            state_rel="Archive/State/tasks/task-2.json",
        )
        _create_archived_card_and_state(
            self.root,
            md_rel="Archive/Tasks/Вторая задача (2).md",
            kind="task",
            entity_id="task-2-dup",
            title="Вторая задача",
            state_rel="Archive/State/tasks/task-2-dup-2.json",
        )
        self.assertTrue(state_sync.is_valid_archive_state_name("task-2.json", "task-2"))
        self.assertTrue(state_sync.is_valid_archive_state_name("task-2-2.json", "task-2"))
        self.assertFalse(state_sync.is_valid_archive_state_name("task-2 copy.json", "task-2"))

        res = check_vault(self.root)
        self.assertEqual(res["status"], "ok", res)
        self.assertEqual(res["sync"], _CLEAN_SYNC)

    def test_non_archive_buckets_disallowed_buckets_and_stray_entries(self) -> None:
        storage.initialize(self.root)
        # Supported non-ARCHIVE_BUCKETS directories in Archive/State/ (projects, directions, teams)
        d_path = storage.create(self.root, "direction", "ИТ-проекты")
        d_rec = storage.read_record(d_path)
        state_store.write_domain(self.root, "direction", d_rec["id"], "entries", {})
        d_rev = state_store.apply_revision(self.root, storage.read_record(d_path))["revision"]
        archive_record(self.root, d_rec["id"], d_rev)

        p_path = storage.create(self.root, "project", "Запуск", direction=None)
        p_rec = storage.read_record(p_path)
        state_store.write_domain(self.root, "project", p_rec["id"], "entries", {})
        p_rev = state_store.apply_revision(self.root, storage.read_record(p_path))["revision"]
        archive_record(self.root, p_rec["id"], p_rev)

        _create_archived_card_and_state(
            self.root,
            md_rel="Archive/People/Группа.md",
            kind="team",
            entity_id="team-archived-1",
            title="Группа",
            state_rel="Archive/State/teams/team-archived-1.json",
        )
        clean = check_vault(self.root)
        self.assertEqual(clean["status"], "ok", clean)
        self.assertEqual(clean["sync"], _CLEAN_SYNC)

        # Missing card in non-ARCHIVE_BUCKETS -> state.orphan
        orphan_proj = self.root / "Archive/State/projects/missing-proj.json"
        orphan_proj.write_text(
            json.dumps({"schema_version": 1, "kind": "project", "id": "missing-proj"}),
            encoding="utf-8",
        )
        self.assertEqual(check_vault(self.root)["sync"]["orphans"], 1)
        orphan_proj.unlink()

        # Disallowed bucket in Archive/State/, unknown dir, stray non-json, .DS_Store ignored
        (self.root / "Settings/State/.DS_Store").write_bytes(b"ignore")
        (self.root / "Archive/State/preferences").mkdir(parents=True, exist_ok=True)
        (self.root / "Settings/State/unknown_bucket").mkdir(parents=True, exist_ok=True)
        (self.root / "Archive/State/tasks").mkdir(parents=True, exist_ok=True)
        (self.root / "Archive/State/tasks/stray.txt").write_text("stray", encoding="utf-8")
        res = check_vault(self.root)
        self.assertEqual(res["status"], "issues")
        self.assertEqual(res["sync"]["damaged"], 3)
        self.assertTrue(all(item["code"] == "state.structure" for item in res["issues"]["items"]))

    def test_sync_conflict_copies_grouping_precedence_and_pagination(self) -> None:
        storage.initialize(self.root)
        direction = storage.read_record(storage.create(self.root, "direction", "ИТ-проекты"))
        task = Planning(self.root).create_task("Собрать релиз", direction=direction["id"])
        tid = task["id"]
        task_path = self.root / task["path"]
        state_store.write_domain(self.root, "task", tid, "scheduleHistory", [])
        state_file = state_store.state_path(self.root, "task", tid)
        state_bytes = state_file.read_bytes()

        # Create sync conflict copies for both .md and .json with the same ID
        for suffix in (" 2", ".sync-conflict-20261220-120000-DEV1", " (conflicted copy 2026-12-20)"):
            state_file.with_name(f"{tid}{suffix}.json").write_bytes(state_bytes)
        task_path.with_name(f"{task_path.stem} 2.md").write_bytes(task_path.read_bytes())

        full = check_vault(self.root, limit=100)
        self.assertEqual(full["status"], "issues")
        self.assertEqual(full["sync"]["conflicts"], 1)
        self.assertEqual(full["sync"]["anomalies"], 1)
        codes = {i["code"] for i in full["issues"]["items"]}
        self.assertIn("state.sync_conflict", codes)
        self.assertIn("record.duplicate_id", codes)
        # issues.total counts rows, not grouped anomalies
        self.assertGreaterEqual(full["issues"]["total"], 5)

        # Group precedence: conflicts > damaged > orphans > drift within one logical group
        from second_brain.vault.vault_check import build_sync_summary
        prec = build_sync_summary(
            [
                ({"code": "state.pair_drift", "path": "a", "line": 0, "message": "d"}, "g1"),
                ({"code": "state.orphan", "path": "a", "line": 0, "message": "o"}, "g1"),
                ({"code": "state.structure", "path": "a", "line": 0, "message": "s"}, "g1"),
                ({"code": "state.sync_conflict", "path": "a", "line": 0, "message": "c"}, "g1"),
            ],
            [],
            incomplete_areas=(),
        )
        self.assertEqual((prec["anomalies"], prec["conflicts"], prec["damaged"], prec["orphans"], prec["drift"]), (1, 1, 0, 0, 0))
        collected = []
        offset = 0
        while offset < full["issues"]["total"]:
            page = check_vault(self.root, limit=2, offset=offset)
            self.assertEqual(page["sync"], full["sync"])
            self.assertEqual(page["issues"]["total"], full["issues"]["total"])
            collected.extend(page["issues"]["items"])
            offset += 2
        self.assertEqual(collected, full["issues"]["items"])

    def test_pair_drift_across_cards_history_plans_reports_and_corrections(self) -> None:
        storage.initialize(self.root)
        # 1. Active .md vs archived .json -> state.pair_drift, and archived .md vs active .json -> state.pair_drift
        d_path = storage.create(self.root, "direction", "Парфюмерия")
        d_id = storage.read_record(d_path)["id"]
        arc_state = self.root / f"Archive/State/directions/{d_id}.json"
        arc_state.parent.mkdir(parents=True, exist_ok=True)
        arc_state.write_text(json.dumps({"schema_version": 1, "kind": "direction", "id": d_id}), encoding="utf-8")
        res = check_vault(self.root)
        self.assertEqual(res["sync"]["drift"], 1)
        self.assertEqual([i["code"] for i in res["issues"]["items"]], ["state.pair_drift"])
        arc_state.unlink()

        # Active state file pointing to an archived project -> state.pair_drift
        (self.root / "Settings/State/projects").mkdir(parents=True, exist_ok=True)
        arc_proj_md, arc_proj_st = _create_archived_card_and_state(
            self.root,
            md_rel="Archive/Projects/Архивный проект.md",
            kind="project",
            entity_id="proj-arc-drift",
            title="Архивный проект",
            state_rel="Settings/State/projects/proj-arc-drift.json",
        )
        res_rev_drift = check_vault(self.root)
        self.assertEqual(res_rev_drift["sync"]["drift"], 1)
        self.assertEqual([i["code"] for i in res_rev_drift["issues"]["items"]], ["state.pair_drift"])
        arc_proj_md.unlink()
        arc_proj_st.unlink()

        # 2. History archive: sealed digest drift + unlinked pair warning (state.uncertain) + missing MD (state.orphan)
        proj_path = storage.create(self.root, "project", "Выпуск серии", direction=d_id)
        proj_rec = storage.read_record(proj_path)
        dated = "2025-01-15"
        updated = (proj_path.read_text(encoding="utf-8") + f"\n## Журнал\n\n### {dated} — Итоги\n\nЗаписали решение.\n")
        proj_path.write_text(updated, encoding="utf-8")
        # Save pre-rotation MD and post-rotation state to model interrupted history archive publish
        orig_proj_md = updated
        preview = rotate(self.root, proj_rec["id"], as_of="2026-12-20", keep_days=10, min_kept=0)
        rotated = rotate(self.root, proj_rec["id"], as_of="2026-12-20", keep_days=10, min_kept=0, apply=str(preview["revision"]))
        arc_rel = rotated["archives"][0]["path"]
        post_proj_md = proj_path.read_text(encoding="utf-8")
        hist_key = sha256(arc_rel.encode()).hexdigest()
        hist_state_path = self.root / f"Archive/State/history/{hist_key}.json"
        self.assertTrue(hist_state_path.is_file())
        self.assertEqual(check_vault(self.root)["status"], "ok")

        # Tamper sealed sha256 in project state -> state.pair_drift (+ project.archive)
        proj_state_path = state_store.state_path(self.root, "project", proj_rec["id"])
        orig_proj_state = proj_state_path.read_bytes()
        proj_state_doc = json.loads(orig_proj_state)
        proj_state_doc["historyArchives"][0]["sha256"] = "0" * 64
        proj_state_path.write_text(json.dumps(proj_state_doc, ensure_ascii=False), encoding="utf-8")
        drift_res = check_vault(self.root)
        self.assertGreaterEqual(drift_res["sync"]["drift"], 1)
        self.assertIn("state.pair_drift", {i["code"] for i in drift_res["issues"]["items"]})

        # Unlinked history pair (interrupted before pointer write) -> state.uncertain warning, exit code 0
        proj_path.write_text(orig_proj_md, encoding="utf-8")
        proj_state_doc_unlinked = dict(proj_state_doc)
        proj_state_doc_unlinked.pop("historyArchives", None)
        proj_state_path.write_text(json.dumps(proj_state_doc_unlinked, ensure_ascii=False), encoding="utf-8")
        uncertain_res = check_vault(self.root)
        self.assertEqual(uncertain_res["status"], "ok", uncertain_res)
        self.assertEqual(uncertain_res["sync"]["anomalies"], 0)
        self.assertEqual(uncertain_res["sync"]["uncertain"], 1)
        self.assertEqual([w["code"] for w in uncertain_res["warnings"]], ["state.uncertain"])
        cli_uncertain = run_cli_json(self.root, "check", expected_status=0)
        self.assertEqual(cli_uncertain["sync"]["uncertain"], 1)

        # Restore project MD + state and delete history MD -> state.orphan
        proj_path.write_text(post_proj_md, encoding="utf-8")
        proj_state_path.write_bytes(orig_proj_state)
        (self.root / arc_rel).unlink()
        orphan_hist = check_vault(self.root)
        self.assertIn("state.orphan", {i["code"] for i in orphan_hist["issues"]["items"]})
        hist_state_path.unlink()
        proj_state_path.unlink()
        proj_path.unlink()

        # 3. Closed cycle snapshot drift on plan
        planning = Planning(self.root)
        plan = planning.create_plan("Квартал 1")
        plan_state_path = state_store.state_path(self.root, "plan", plan["id"])
        state_store.write_domain(self.root, "plan", plan["id"], "closedSnapshot", {"rows": []})
        plan_drift = check_vault(self.root)
        self.assertEqual(plan_drift["sync"]["drift"], 1)
        self.assertIn("state.pair_drift", {i["code"] for i in plan_drift["issues"]["items"]})
        plan_state_path.unlink()

        # 4. Report evidence & KR readiness/resolution checks
        note_path = storage.create(self.root, "note", "Факт", direction=d_id, body="Проверено стендом.\n")
        note = storage.read_record(note_path)
        note_rel = note_path.relative_to(self.root).as_posix()
        note_line = note_path.read_text(encoding="utf-8").splitlines().index("Проверено стендом.") + 1
        issue = reports.save_issue(
            self.root,
            title="Выпуск 1",
            body="Итоги периода.",
            template_id="weekly-direction",
            template_version=1,
            sources=[{"path": note_rel, "line": note_line, "quote": "Проверено стендом."}],
        )
        rep_state = state_store.state_path(self.root, "report_issue", issue["id"])
        orig_rep_state = rep_state.read_bytes()
        rep_state.write_text(
            json.dumps({"schema_version": 1, "kind": "report_issue", "id": issue["id"], "sources": "invalid"}),
            encoding="utf-8",
        )
        self.assertIn("state.structure", {i["code"] for i in check_vault(self.root)["issues"]["items"]})
        rep_state.write_bytes(orig_rep_state)
        # Tampering sources in report state while card keeps evidence_hash causes report.evidence -> state.pair_drift
        rep_doc = json.loads(orig_rep_state)
        rep_doc["sources"] = []
        rep_state.write_text(json.dumps(rep_doc, ensure_ascii=False), encoding="utf-8")
        rep_drift = check_vault(self.root)
        self.assertIn("state.pair_drift", {i["code"] for i in rep_drift["issues"]["items"]})
        self.assertGreaterEqual(rep_drift["sync"]["drift"], 1)
        rep_state.unlink()
        (self.root / issue["path"]).unlink()

        task = planning.create_task("КР-задача", direction=d_id)
        task_state_path = state_store.state_path(self.root, "task", task["id"])
        task_state_path.parent.mkdir(parents=True, exist_ok=True)
        task_state_path.write_text(
            json.dumps({"schema_version": 1, "kind": "task", "id": task["id"], "resolution": {"bad": True}}),
            encoding="utf-8",
        )
        self.assertIn("state.structure", {i["code"] for i in check_vault(self.root)["issues"]["items"]})
        task_state_path.unlink()

        # 5. history_corrections (.undo.json digest drift) & arrivals (may outlive Inbox) & receipts (orphan)
        req_id = "req-1"
        req_hex = sha256(req_id.encode()).hexdigest()
        hc_dir = self.root / "Settings/State/history_corrections"
        hc_dir.mkdir(parents=True, exist_ok=True)
        main_raw = json.dumps({"schema": 1, "requestId": req_id, "at": "2026-12-20T00:00:00Z", "actor": "manual", "preview": "x", "files": [], "images": {}}).encode()
        (hc_dir / f"{req_hex}.json").write_bytes(main_raw)
        (hc_dir / f"{req_hex}.undo.json").write_text(
            json.dumps({"schema": 1, "requestId": req_id, "at": "2026-12-20T00:01:00Z", "actor": "manual", "reverses": "f" * 64}),
            encoding="utf-8",
        )
        self.assertIn("state.pair_drift", {i["code"] for i in check_vault(self.root)["issues"]["items"]})
        (hc_dir / f"{req_hex}.json").unlink()
        self.assertIn("state.orphan", {i["code"] for i in check_vault(self.root)["issues"]["items"]})
        (hc_dir / f"{req_hex}.undo.json").unlink()

        # Capture outlives Inbox -> clean; receipt without Processed -> state.orphan
        cap = Capture(self.root).save_text("Быстрый захват", "Захват")
        (self.root / cap["path"]).unlink()
        self.assertEqual(check_vault(self.root)["status"], "ok")

        orphan_rec = self.root / f"Settings/State/receipts/{'a' * 64}.json"
        orphan_rec.parent.mkdir(parents=True, exist_ok=True)
        orphan_rec.write_text(json.dumps({"schema_version": 1, "kind": "receipt", "id": "a" * 64}), encoding="utf-8")
        self.assertIn("state.orphan", {i["code"] for i in check_vault(self.root)["issues"]["items"]})

    def test_unreadable_symlink_and_transaction_pending_null_counters(self) -> None:
        storage.initialize(self.root)
        # Symlink in Archive/State/tasks/ + missing task card must NOT emit false state.orphan
        outside = self.root.parent / "outside.json"
        outside.write_text('{"schema_version": 1, "kind": "task", "id": "sym-task"}', encoding="utf-8")
        sym_dir = self.root / "Archive/State/tasks"
        sym_dir.mkdir(parents=True, exist_ok=True)
        (sym_dir / "sym-task.json").symlink_to(outside)

        sym_res = check_vault(self.root)
        self.assertEqual(sym_res["status"], "incomplete")
        self.assertFalse(sym_res["sync"]["complete"])
        self.assertNotIn("state.orphan", {i["code"] for i in sym_res["issues"]["items"]})
        self.assertIn("state.unreadable", {i["code"] for i in sym_res["issues"]["items"]})
        self.assertIsNone(sym_res["sync"]["orphans"])
        self.assertIsNone(sym_res["sync"]["conflicts"])
        self.assertGreaterEqual(sym_res["sync"]["damaged"], 1)
        self.assertIn("archiveState", sym_res["sync"]["incompleteFields"])
        (sym_dir / "sym-task.json").unlink()

        if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() != 0:
            locked_dir = self.root / "Settings/State/tasks"
            locked_dir.mkdir(parents=True, exist_ok=True)
            locked_dir.chmod(0o000)
            try:
                chmod_res = check_vault(self.root)
                self.assertEqual(chmod_res["status"], "incomplete")
                self.assertFalse(chmod_res["sync"]["complete"])
                self.assertIn("settingsState", chmod_res["sync"]["incompleteFields"])
            finally:
                locked_dir.chmod(0o755)

        # transaction.pending -> ALL sync counters are None
        tx = storage.tx_journal(self.root)
        tx.parent.mkdir(parents=True, exist_ok=True)
        tx.write_text("{}", encoding="utf-8")
        pending_res = check_vault(self.root)
        self.assertEqual(pending_res["status"], "incomplete")
        self.assertEqual(pending_res["sync"], {
            "version": 1,
            "complete": False,
            "anomalies": None,
            "conflicts": None,
            "damaged": None,
            "orphans": None,
            "drift": None,
            "uncertain": None,
            "incompleteFields": ["transaction.pending"],
        })

    def test_check_snapshots_sqlite_robustness_legacy_and_attention(self) -> None:
        storage.initialize(self.root)
        cache = self.root.parent / "cache"
        with patch.dict(os.environ, {"XDG_CACHE_HOME": str(cache), "LOCALAPPDATA": str(cache)}):
            # Absent DB -> (None, None) and does NOT create DB
            self.assertEqual(check_snapshots.latest_status(self.root), (None, None))
            att_empty = overview_attention(self.root)
            self.assertIsNone(att_empty["lastCheck"])
            self.assertIsNone(att_empty["snapshotReadError"])
            self.assertFalse(cache.exists())

            # Verify timeout >= 15.0 and PRAGMA busy_timeout = 15000
            db_path = cache / "tmp_test.sqlite3"
            db_path.parent.mkdir(parents=True, exist_ok=True)
            with patch("second_brain.vault.check_snapshots.sqlite3.connect", wraps=sqlite3.connect) as mock_connect:
                conn = check_snapshots._connect(db_path, readonly=False)
                try:
                    self.assertGreaterEqual(mock_connect.call_args.kwargs.get("timeout", 0), 15.0)
                    busy = conn.execute("PRAGMA busy_timeout").fetchone()[0]
                    self.assertGreaterEqual(busy, 15000)
                finally:
                    conn.close()

            # Legacy snapshot saved without `sync` yields sync=None in latest_status, check_vault, and attention
            legacy_meta = check_snapshots.save(
                self.root,
                {"status": "ok", "scope": "vault", "checkedAt": "2026-12-01T00:00:00+00:00", "checked": {"cards": 0, "originals": 0, "receipts": 0, "rules": 0}},
                [],
            )
            snap, err = check_snapshots.latest_status(self.root)
            self.assertIsNone(err)
            self.assertEqual(snap["snapshot"], legacy_meta["snapshot"])
            self.assertIsNone(snap["sync"])
            self.assertEqual(snap["scope"], "vault")
            legacy_read = check_vault(self.root, snapshot=legacy_meta["snapshot"])
            self.assertIsNone(legacy_read.get("sync"))

            att_legacy = overview_attention(self.root)
            self.assertIsNone(att_legacy["snapshotReadError"])
            self.assertIsNone(att_legacy["lastCheck"]["sync"])
            self.assertEqual(att_legacy["lastCheck"]["scope"], "vault")

            # New snapshot retains saved sync even after vault files change, and overview does NOT re-scan
            live = check_vault(self.root, snapshot="new")
            token = live["snapshot"]
            (self.root / "Archive/State/tasks").mkdir(parents=True, exist_ok=True)
            (self.root / "Archive/State/tasks/added-later.json").write_text("{", encoding="utf-8")
            cached = check_vault(self.root, snapshot=token)
            self.assertEqual(cached["sync"], _CLEAN_SYNC)
            self.assertEqual(cached["issues"]["total"], 0)

            with patch("second_brain.vault.state_sync.scan_state_sync", side_effect=AssertionError("overview must not re-scan")):
                att_ok = overview_attention(self.root)
            self.assertIsNone(att_ok["snapshotReadError"])
            self.assertEqual(att_ok["lastCheck"]["scope"], "vault")
            self.assertEqual(att_ok["lastCheck"]["sync"], _CLEAN_SYNC)

            # Concurrent check + attention reads succeed without SQLITE_BUSY
            with ThreadPoolExecutor(4) as pool:
                snaps = list(pool.map(lambda _: check_vault(self.root, snapshot="new"), range(4)))
                atts = list(pool.map(lambda _: overview_attention(self.root), range(4)))
            self.assertEqual(len({s["snapshot"] for s in snaps}), 4)
            self.assertTrue(all(a["snapshotReadError"] is None and a["lastCheck"] is not None for a in atts))

            # Corrupt SQLite DB -> latest_status returns (None, err) and attention surfaces snapshotReadError
            real_db = next(cache.rglob("results.sqlite3"))
            real_db.write_bytes(b"not a sqlite database")
            corrupt_snap, corrupt_err = check_snapshots.latest_status(self.root)
            self.assertIsNone(corrupt_snap)
            self.assertIsInstance(corrupt_err, str)
            self.assertTrue(corrupt_err)
            att_corrupt = overview_attention(self.root)
            self.assertIsNone(att_corrupt["lastCheck"])
            self.assertEqual(att_corrupt["snapshotReadError"], corrupt_err)

    def test_privacy_guard_for_personalization_and_owner_profile(self) -> None:
        storage.initialize(self.root)
        direction = storage.read_record(storage.create(self.root, "direction", "Личное"))
        # Create owner + team via Teams API (never reading People/*.md or Settings/Owner.md directly)
        teams = Teams(self.root)
        owner = teams.create_person("Александра Орлова", request_id="sync-priv-owner")
        team = teams.create("Семья", request_id="sync-priv-team")
        teams.set_context(revision=teams.context()["revision"], owner=owner["id"], team=team["id"])

        # Add personalization rule with secret value and corrupt its control seal
        secret_value = "секретныйТерминВладельцаXYZ"
        view = personalization.owner_view(self.root)
        personalization.owner_apply(
            self.root,
            {
                "action": "save",
                "operation": "glossary",
                "key": "glossary.term",
                "scope": "direction",
                "scope_id": direction["id"],
                "term": secret_value,
                "value": "значение термина",
            },
            view["revision"],
        )
        ctrl_path = self.root / "Settings/State/preferences/control.json"
        ctrl = json.loads(ctrl_path.read_text(encoding="utf-8"))
        ctrl["seal"] = "0" * 64
        ctrl_path.write_text(json.dumps(ctrl, ensure_ascii=False), encoding="utf-8")

        # Also break owner state id so owner check fires without leaking private owner text
        owner_state = state_store.state_path(self.root, "owner", "profile")
        if owner_state.is_file():
            owner_doc = json.loads(owner_state.read_text(encoding="utf-8"))
            owner_doc["id"] = "wrong-owner-id"
            owner_state.write_text(json.dumps(owner_doc, ensure_ascii=False), encoding="utf-8")

        res = check_vault(self.root)
        dumped = json.dumps(res, ensure_ascii=False)
        self.assertNotIn(secret_value, dumped)
        self.assertNotIn("Александра Орлова", dumped)
        pers_items = [i for i in res["issues"]["items"] if i["code"].startswith("personalization.")]
        self.assertTrue(pers_items)
        for item in pers_items:
            self.assertEqual(item["path"], "Settings")
            self.assertEqual(item["message"], "Проверьте настройки в разделе «Персонализация».")

        # Verify CLI check exits 1 on issues and preserves privacy
        cli_res = run_cli(self.root, "--json", "check")
        self.assertEqual(cli_res.returncode, 1)
        self.assertNotIn(secret_value, cli_res.stdout)

    def test_check_snapshots_concurrent_2w_4r_stress(self) -> None:
        storage.initialize(self.root)
        cache = self.root.parent / "cache_stress"
        with patch.dict(os.environ, {"XDG_CACHE_HOME": str(cache), "LOCALAPPDATA": str(cache)}):
            check_vault(self.root, snapshot="new")

            def writer() -> int:
                for i in range(6):
                    check_snapshots.save(
                        self.root,
                        {"status": "ok", "scope": "vault", "checkedAt": f"2026-12-20T00:00:0{i}+00:00",
                         "checked": {"cards": i, "originals": 0, "receipts": 0, "rules": 0}, "sync": _CLEAN_SYNC},
                        [],
                    )
                return 6

            def reader() -> int:
                for _ in range(15):
                    snap, err = check_snapshots.latest_status(self.root)
                    self.assertIsNone(err)
                    self.assertIsNotNone(snap)
                return 15

            with ThreadPoolExecutor(6) as pool:
                wfs = [pool.submit(writer) for _ in range(2)]
                rfs = [pool.submit(reader) for _ in range(4)]
                self.assertEqual([w.result() for w in wfs], [6, 6])
                self.assertEqual([r.result() for r in rfs], [15, 15, 15, 15])

    def test_context_skills_single_pass_diagnostics_and_unreadable_parity_cs12(self) -> None:
        from second_brain.vault import api as vault_api
        storage.initialize(self.root)
        rev = vault_api.context_owner_view(self.root)["revision"]
        vault_api.context_apply_owner_action(self.root, {
            "action": "save_pair", "skill": {"title": "Синхр", "body": "Текст."},
            "binding": {"target": {"kind": "vault"}, "coverage": "subtree", "operations": ["analyze"], "match": "always"},
        }, expected_revision=rev)
        with patch.object(personalization, "check", wraps=personalization.check) as spy_p5, patch.object(
            personalization, "check_context_issues", wraps=personalization.check_context_issues
        ) as spy_ctx:
            clean = check_vault(self.root)
            self.assertEqual(clean["sync"], _CLEAN_SYNC)
            self.assertEqual(spy_p5.call_args.kwargs.get("include_context"), False)
            self.assertEqual(spy_ctx.call_count, 1)
        ctx_dir = self.root / "Settings/Workflows/Context"
        (ctx_dir / "Skills").mkdir(exist_ok=True)
        for p in sorted(ctx_dir.rglob("*"), reverse=True):
            p.unlink() if p.is_file() else p.rmdir()
        ctx_dir.rmdir()
        ctx_dir.write_text("not a dir", encoding="utf-8")
        bad = check_vault(self.root)
        self.assertEqual((bad["status"], bad["sync"]["complete"]), ("incomplete", False))
        self.assertIn("preferences", bad["sync"]["incompleteFields"])
        self.assertIn("state.unreadable", {i["code"] for i in bad["issues"]["items"]})


if __name__ == "__main__":
    unittest.main()
