from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from examples import working_vault
from second_brain import mcp_server
from second_brain.core import draft_store, op_log, storage
from second_brain.inbox import api as inbox_api
from second_brain.inbox import batch_apply, batch_models, inbox_activity, inbox_chunk_session, staged_overlay
from second_brain.people.api import Teams
from second_brain.search import api as search_api
from second_brain.vault import api as vault_api

if __package__:
    from . import test_architecture as architecture
    from .cli_test_helpers import run_cli_json
    from .vault_test_helpers import call_mcp
else:
    import test_architecture as architecture
    from cli_test_helpers import run_cli_json
    from vault_test_helpers import call_mcp


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class InboxDraftBatchTests(unittest.TestCase):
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
        self.dir_pers = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]
        inbox_api.Routing(self.root).set_rule(
            self.dir_it, "События проектов.", project_fields=["event", "summary"],
            direction_fields=["event"], person_visibilities=["shared"],
        )
        self.proj_path = storage.create(self.root, "project", "Биллинг Q4", direction=self.dir_it)
        self.proj = storage.read_record(self.proj_path)
        self.proj_rel = self.proj_path.relative_to(self.root).as_posix()

    def _snapshot_live_vault(self, root: Path) -> dict[str, bytes]:
        snap: dict[str, bytes] = {}
        for path in sorted(root.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if rel.startswith(".second-brain/draft_work/") or rel == ".second-brain.lock":
                continue
            snap[rel] = path.read_bytes()
        return snap

    def _write_two_window_note(self, root: Path, name: str = "sync.md") -> Path:
        lines = [
            "# Синк по биллингу",
            "2026-10-12 — контекст первой строки.",
            "2026-10-12 — «Биллинг Q4»: перенесли стенд на новый кластер.",
            "2026-10-13 — уточнить статус тестового окружения у владельца.",
        ]
        path = root / "Inbox" / name
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_pre_decomposition_sizes_and_zero_sccs(self) -> None:
        inbox_dir = Path(inbox_api.__file__).resolve().parent
        self.assertLessEqual(len((inbox_dir / "batch.py").read_text(encoding="utf-8").splitlines()), 500)
        self.assertLessEqual(len((inbox_dir / "batch_models.py").read_text(encoding="utf-8").splitlines()), 500)
        self.assertLessEqual(len((inbox_dir / "batch_apply.py").read_text(encoding="utf-8").splitlines()), 500)
        self.assertLessEqual(len((inbox_dir / "staged_overlay.py").read_text(encoding="utf-8").splitlines()), 650)
        modules, edges = architecture._module_import_graph()
        self.assertEqual(architecture._tarjan_sccs(modules, edges), [])

    def test_strict_whitelist_rejects_unsupported_actions_and_limits(self) -> None:
        self._write_two_window_note(self.root, "wl.md")
        draft = vault_api.create_draft(self.root, scenario="inbox_batch", intent="Whitelist test")
        did = draft["draftId"]

        w1 = vault_api.prepare_inbox_draft_chunk(self.root, draft_id=did, generation=0, path="Inbox/wl.md", window_size=2)
        self.assertEqual(w1["generation"], 0)
        self.assertEqual(draft_store.get_draft(self.root, did)["generation"], 0)
        p_code = next(p["code"] for p in w1["projects"] if p["title"] == "Биллинг Q4")
        d_code = next(d["code"] for d in w1["directions"] if d["title"] == "ИТ-проекты")

        # Reject suggestions, disallowed action kinds, same_as, and extra project_event fields
        bad_payloads = [
            {"actions": [{"kind": "context", "lines": [1, 2]}], "suggestions": [{"kind": "suggest_project", "direction": d_code, "title": "X", "line": 2, "anchor": "контекст"}]},
            {"actions": [{"kind": "suggest_okr_task", "kr": "k1", "title": "Y", "line": 2, "anchor": "контекст"}]},
            {"actions": [{"kind": "person", "target": "u1", "direction": d_code, "fact_kind": "role", "visibility": "shared", "line": 2, "anchor": "контекст"}]},
            {"actions": [{"kind": "direction_event", "target": d_code, "line": 2, "anchor": "контекст", "date": "2026-10-12", "text": "x"}]},
            {"actions": [{"kind": "direction", "target": d_code, "field": "summary", "value": "x", "line": 2, "anchor": "контекст"}]},
            {"actions": [{"kind": "project", "target": p_code, "field": "due", "value": "2026-12-01", "line": 2, "anchor": "контекст"}]},
            {"actions": [{"kind": "context", "line": 2, "anchor": "контекст", "same_as": "e1"}]},
        ]
        for bad in bad_payloads:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                vault_api.apply_inbox_draft_chunk(
                    self.root, draft_id=did, generation=0, chunk_id=w1["chunkId"],
                    actions=bad["actions"], suggestions=bad.get("suggestions"),
                )

        # Attachment rejected in 1A.4
        att = self.root / "Inbox/shot.png"
        att.write_bytes(b"\x89PNG\r\n\x1a\n")
        with self.assertRaises(ValueError):
            vault_api.prepare_inbox_draft_chunk(self.root, draft_id=did, generation=0, path="Inbox/shot.png")
        att.unlink()

        # Window 1 with 1 project_event succeeds (gen 0 -> 1); Window 2 adding a 2nd project_event fails; switching source fails; >2 windows fails
        w1_full = vault_api.prepare_inbox_draft_chunk(self.root, draft_id=did, generation=0, path="Inbox/wl.md", window_size=3)
        vault_api.apply_inbox_draft_chunk(
            self.root, draft_id=did, generation=0, chunk_id=w1_full["chunkId"],
            actions=[
                {"kind": "context", "lines": [1, 2]},
                {"kind": "project_event", "target": p_code, "line": 3, "anchor": "перенесли стенд",
                 "date": "2026-10-12", "text": "Перенесли стенд на новый кластер."},
            ],
        )
        other_note = self.root / "Inbox/other.md"
        other_note.write_text("# Другой\nСтрока.\n", encoding="utf-8")
        with self.assertRaises(storage.ConflictError):
            vault_api.prepare_inbox_draft_chunk(self.root, draft_id=did, generation=1, path="Inbox/other.md")

        w2 = vault_api.prepare_inbox_draft_chunk(self.root, draft_id=did, generation=1, path="Inbox/wl.md", window_size=2)
        with self.assertRaises(ValueError):
            vault_api.apply_inbox_draft_chunk(
                self.root, draft_id=did, generation=1, chunk_id=w2["chunkId"],
                actions=[{"kind": "project_event", "target": p_code, "line": 4, "anchor": "уточнить статус",
                          "date": "2026-10-13", "text": "Второе событие."}],
            )
        # Valid Window 2 triage -> generation 2; Window 3 refused (> 2 windows)
        vault_api.apply_inbox_draft_chunk(
            self.root, draft_id=did, generation=1, chunk_id=w2["chunkId"],
            actions=[{"kind": "triage", "line": 4, "anchor": "уточнить статус", "reason": "Нужно решение владельца"}],
        )
        with self.assertRaises(ValueError):
            vault_api.apply_inbox_draft_chunk(
                self.root, draft_id=did, generation=2, chunk_id=w2["chunkId"], actions=[],
            )

    def test_two_window_isolation_arrival_reuse_privacy_diff_algebra_and_discard(self) -> None:
        note = self._write_two_window_note(self.root, "isolated.md")
        raw_note = note.read_bytes()
        digest = _sha256(raw_note)
        search_api.rebuild(self.root)

        # Pre-seed a stale live chunk session to confirm draft prune_old_sessions does NOT touch live sessions
        live_sess_dir = self.root / ".second-brain/chunk_sessions"
        live_sess_dir.mkdir(parents=True, exist_ok=True)
        live_old = live_sess_dir / "chk_000000000001.json"
        live_old.write_text('{"chunkId":"chk_000000000001"}', encoding="utf-8")
        old_time = time.time() - (48 * 3600)
        os.utime(live_old, (old_time, old_time))

        # Pre-create identical Sources/Originals & Archive/Inbox to test reuse without conflict
        orig_p = self.root / f"Sources/Originals/{digest}.md"
        orig_p.parent.mkdir(parents=True, exist_ok=True)
        orig_p.write_bytes(raw_note)
        arch_p = self.root / "Archive/Inbox/isolated.md"
        arch_p.parent.mkdir(parents=True, exist_ok=True)
        arch_p.write_bytes(raw_note)

        # Add a personal fact on this source with remaining="queue" so lines 3-4 remain for 2-window draft & draft is private
        teams = Teams(self.root)
        owner = teams.create_person("Олег Смирнов", request_id="p-own-1")
        with patch.object(inbox_activity, "remember_inbox_date"):
            inbox_api.Inbox(self.root).process({
                "path": "Inbox/isolated.md",
                "revision": digest,
                "person": {"id": owner["id"]},
                "facts": [{"kind": "observation", "direction": self.dir_pers, "visibility": "personal", "line": 2, "text": "контекст первой строки."}],
                "remaining": "queue",
            })

        live_before = self._snapshot_live_vault(self.root)
        draft = vault_api.create_draft(self.root, scenario="inbox_batch", intent="Изолированный разбор")
        did = draft["draftId"]

        # Seed expired draft session in g0 to test isolated prune_old_sessions
        g0_sess = staged_overlay.sessions_dir_for_generation(self.root, did, 0)
        g0_sess.mkdir(parents=True, exist_ok=True)
        g0_old = g0_sess / "chk_000000000002.json"
        g0_old.write_text('{"chunkId":"chk_000000000002"}', encoding="utf-8")
        os.utime(g0_old, (old_time, old_time))

        w1 = vault_api.prepare_inbox_draft_chunk(self.root, draft_id=did, generation=0, path="Inbox/isolated.md", window_size=3)
        self.assertEqual(draft_store.get_draft(self.root, did)["generation"], 0)
        self.assertFalse(g0_old.exists())
        self.assertTrue(live_old.exists())
        self.assertEqual(self._snapshot_live_vault(self.root), live_before)

        p_code = next(p["code"] for p in w1["projects"] if p["title"] == "Биллинг Q4")
        stamp = datetime(2026, 10, 12, 9, 0, tzinfo=timezone.utc)
        with patch.object(inbox_activity, "_folder_dates", return_value={note: stamp}):
            res1 = vault_api.apply_inbox_draft_chunk(
                self.root, draft_id=did, generation=0, chunk_id=w1["chunkId"],
                default_context=True,
                actions=[
                    {"kind": "project_event", "target": p_code, "line": 3, "anchor": "перенесли стенд",
                     "date": "2026-10-12", "text": "Перенесли стенд на новый кластер."},
                ],
            )
        self.assertEqual(res1["generation"], 1)
        self.assertEqual(self._snapshot_live_vault(self.root), live_before)

        # Window 2 reads Window 1's staged receipt, original line numbers, history_links, and updated project card
        w2 = vault_api.prepare_inbox_draft_chunk(self.root, draft_id=did, generation=1, path="Inbox/isolated.md", window_size=2)
        self.assertEqual(w2["generation"], 1)
        self.assertEqual([ln["n"] for ln in w2["lines"]], [4])
        with staged_overlay.StagedVaultView(self.root, did, 1, vault_binding=draft_store.get_draft(self.root, did)["binding"]) as view:
            assert view.stage is not None
            proj_staged = (view.stage / self.proj_rel).read_text(encoding="utf-8")
            self.assertIn("Перенесли стенд на новый кластер.", proj_staged)
            self.assertTrue((view.stage / f"Settings/State/receipts/{digest}.json").is_file())
            self.assertTrue(list((view.stage / "Settings/State/history_links").glob("*.json")))

        with patch.object(inbox_activity, "_folder_dates", return_value={note: stamp}):
            res2 = vault_api.apply_inbox_draft_chunk(
                self.root, draft_id=did, generation=1, chunk_id=w2["chunkId"],
                actions=[{"kind": "context", "line": 4, "anchor": "уточнить статус"}],
            )
        self.assertEqual(res2["generation"], 2)
        self.assertTrue(res2["fileComplete"])
        self.assertEqual(self._snapshot_live_vault(self.root), live_before)

        # Private context masking on non-owner diff vs owner diff; arrival staged (before=None)
        masked_diff = vault_api.diff_draft(self.root, did, personal=False)
        self.assertTrue(masked_diff["private"])
        self.assertTrue(masked_diff["diff"]["suppressed"])
        owner_diff = vault_api.diff_draft(self.root, did, personal=True, session_scope="own-1")
        self.assertFalse(owner_diff["diff"]["suppressed"])
        by_path = {e["relPath"]: e for e in owner_diff["entries"]}
        self.assertIn(f"Sources/Arrivals/{digest}.md", by_path)
        self.assertIsNone(by_path[f"Sources/Arrivals/{digest}.md"]["beforeSha"])
        # Identical pre-existing Originals & Archive/Inbox were reused (not duplicated as creates)
        self.assertNotIn(f"Sources/Originals/{digest}.md", by_path)
        self.assertNotIn("Archive/Inbox/isolated.md", by_path)
        self.assertIn("Inbox/isolated.md", by_path)

        # Cumulative net diff algebra: create+delete of new path -> empty; edit+delete of existing -> retains before_live
        work_root = staged_overlay.draft_work_root(self.root, did)
        tmp_stage = self.base / "algebra_stage"
        tmp_stage.mkdir(parents=True, exist_ok=True)
        (tmp_stage / "Projects").mkdir(parents=True, exist_ok=True)
        (tmp_stage / self.proj_rel).write_bytes(b"updated-proj\n")
        base_v: dict[str, str | None] = {}
        m1, wset, dset, *_ = batch_apply.build_cumulative_manifest(
            self.root, tmp_stage, work_root, {"Sources/Processed/new_gone.md", self.proj_rel},
            base_v, {}, {self.proj_rel: {"record_kind": "project", "record_id": self.proj["id"]}},
            "Inbox/isolated.md", digest, True, False,
        )
        self.assertTrue(set(wset).isdisjoint(dset))
        self.assertNotIn("Sources/Processed/new_gone.md", {e["rel_path"] for e in m1})

        # Discard cleans up .second-brain/draft_work/<draft_id>
        self.assertTrue(work_root.is_dir())
        vault_api.discard_draft(
            self.root, did, review_revision=owner_diff["reviewRevision"],
            owner_session="own-1", interface="web", actor="manual", reason="cleanup",
        )
        self.assertFalse(work_root.exists())
        self.assertEqual(self._snapshot_live_vault(self.root), live_before)

    def test_commit_archive_copy_true_false_cli_mcp_and_synthetic_vault(self) -> None:
        # 1. archive_copy=False flow via Python + OwnerSession commit in 1 op_id
        (self.root / "Settings/Inbox.md").write_text("---\ntype: settings\narchive_copy: false\n---\n", encoding="utf-8")
        note1 = self._write_two_window_note(self.root, "no_archive.md")
        d1_sha = _sha256(note1.read_bytes())
        d1 = vault_api.create_draft(self.root, scenario="inbox_batch", intent="archive_copy=false")
        w1 = vault_api.prepare_inbox_draft_chunk(self.root, draft_id=d1["draftId"], generation=0, path="Inbox/no_archive.md", window_size=2)
        p_code = next(p["code"] for p in w1["projects"] if p["title"] == "Биллинг Q4")
        vault_api.apply_inbox_draft_chunk(
            self.root, draft_id=d1["draftId"], generation=0, chunk_id=w1["chunkId"],
            actions=[{"kind": "context", "lines": [1, 2]}],
        )
        w2 = vault_api.prepare_inbox_draft_chunk(self.root, draft_id=d1["draftId"], generation=1, path="Inbox/no_archive.md", window_size=2)
        vault_api.apply_inbox_draft_chunk(
            self.root, draft_id=d1["draftId"], generation=1, chunk_id=w2["chunkId"],
            actions=[
                {"kind": "project_event", "target": p_code, "line": 3, "anchor": "перенесли стенд", "date": "2026-10-12", "text": "Стенд перенесён."},
                {"kind": "context", "line": 4, "anchor": "уточнить статус"},
            ],
        )
        val1 = vault_api.validate_draft(self.root, d1["draftId"], 2, persist=True, personal=True, session_scope="s-1")
        self.assertTrue(val1["ok"])
        c1 = vault_api.commit_draft(
            self.root, d1["draftId"], review_revision=val1["reviewRevision"],
            request_id="ib-no-arch-1", owner_session="s-1", interface="web", actor="manual",
        )
        self.assertTrue(c1["committed"])
        self.assertFalse(note1.exists())
        self.assertFalse((self.root / "Archive/Inbox/no_archive.md").exists())
        self.assertTrue((self.root / f"Sources/Originals/{d1_sha}.md").is_file())
        self.assertEqual(vault_api.ops_list(self.root)["total"], 1)
        self.assertEqual(vault_api.check_vault(self.root)["status"], "ok")

        # 2. Synthetic 3-directions vault (archive_copy=True default) using CLI Window 1 + MCP Window 2 -> 1 op_id commit
        syn_root = working_vault.generate(self.base / "synthetic")
        syn_note = self._write_two_window_note(syn_root, "syn_batch.md")
        syn_note.write_text(
            "# Синк по Атласу\n2026-10-12 — контекст печати.\n"
            "2026-10-12 — «Выпуск атласа маршрутов»: согласовали матовую бумагу для тиража.\n"
            "2026-10-13 — проверить тираж открыток.\n",
            encoding="utf-8",
        )
        syn_dirs = {r["title"]: r["id"] for _, r in storage.iter_records(syn_root) if r["type"] == "direction"}
        inbox_api.Routing(syn_root).set_rule(syn_dirs["Городская типография"], "События проектов.", project_fields=["event", "summary"])

        # Window 1 via CLI
        d_cli = run_cli_json(syn_root, "draft", "create", "--scenario", "inbox-batch", "--intent", "CLI+MCP synthetic")
        syn_did = d_cli["draftId"]
        cli_w1 = run_cli_json(
            syn_root, "inbox-prepare-chunk", "--draft-id", syn_did, "--generation", "0",
            "--path", "Inbox/syn_batch.md", "--window-size", "2",
        )
        self.assertEqual(cli_w1["generation"], 0)
        cli_res1 = run_cli_json(
            syn_root, "inbox-apply-chunk", "--draft-id", syn_did, "--generation", "0",
            data={"chunk_id": cli_w1["chunkId"], "actions": [{"kind": "context", "lines": [1, 2]}]},
        )
        self.assertEqual(cli_res1["generation"], 1)

        # Window 2 via MCP (inbox_read -> prepare_chunk, inbox_manage -> apply_chunk, draft_manage -> validate)
        mcp = mcp_server.SecondBrainMCPServer(syn_root)
        self.addCleanup(mcp.close)
        mcp_w2 = call_mcp(mcp, "inbox_read", {
            "action": "prepare_chunk", "draft_id": syn_did, "generation": 1, "path": "Inbox/syn_batch.md", "window_size": 2,
        })
        p_atlas = next(p["code"] for p in mcp_w2["projects"] if p["title"] == "Выпуск атласа маршрутов")
        mcp_res2 = call_mcp(mcp, "inbox_manage", {
            "action": "apply_chunk", "draft_id": syn_did, "generation": 1, "chunk_id": mcp_w2["chunkId"],
            "actions": [
                {"kind": "project_event", "target": p_atlas, "line": 3, "anchor": "согласовали матовую бумагу",
                 "date": "2026-10-12", "text": "Согласовали матовую бумагу для тиража."},
                {"kind": "context", "line": 4, "anchor": "проверить тираж"},
            ],
        })
        self.assertEqual(mcp_res2["generation"], 2)
        call_mcp(mcp, "draft_manage", {"action": "validate", "draft_id": syn_did, "persist": True})

        owner_diff = vault_api.diff_draft(syn_root, syn_did, personal=True, session_scope="syn-own")
        syn_commit = vault_api.commit_draft(
            syn_root, syn_did, review_revision=owner_diff["reviewRevision"],
            request_id="syn-ib-1", owner_session="syn-own", interface="web", actor="manual",
        )
        self.assertTrue(syn_commit["committed"])
        self.assertTrue(syn_commit["originalPreserved"])
        self.assertFalse(syn_note.exists())
        self.assertTrue((syn_root / "Archive/Inbox/syn_batch.md").is_file())
        self.assertEqual(vault_api.ops_list(syn_root)["total"], 1)
        self.assertEqual(vault_api.check_vault(syn_root)["status"], "ok")


if __name__ == "__main__":
    unittest.main()
