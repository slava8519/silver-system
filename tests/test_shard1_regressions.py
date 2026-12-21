from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples import working_vault
from second_brain.core import draft_store, storage
from second_brain.inbox import api as inbox_api
from second_brain.inbox import inbox_activity
from second_brain.planning.api import Cycles, Planning
from second_brain.vault import api as vault_api


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Shard1RegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = working_vault.generate(self.base / "vault")
        self.state_home = self.base / "state_home"
        self.state_home.mkdir()
        env_patch = patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(self.state_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        (self.root / "Settings/Drafts.md").write_text(
            "---\ntype: doc\nschema_version: 1\nallow_interactive: true\n---\n",
            encoding="utf-8",
        )

    def test_shared_inbox_batch_undo_allowed_in_personal_false_mode(self) -> None:
        """Non-private inbox_batch commit must remain undoable via default personal=False (CLI/MCP)."""
        ws = vault_api.Workspace(self.root)
        atlas = next(r for r in ws.overview()["records"] if r.get("type") == "project" and r.get("title") == "Выпуск атласа маршрутов")
        inbox_api.Routing(self.root).set_rule(str(atlas["direction"]), "События проектов.", project_fields=["event", "summary"])

        note = self.root / "Inbox/shared_batch.md"
        note.write_text(
            "# Общий синк\n"
            "2026-12-10 — контекст первой строки.\n"
            "2026-12-11 — «Выпуск атласа маршрутов»: согласовали матовую бумагу.\n"
            "2026-12-12 — контекст последней строки.\n",
            encoding="utf-8",
        )
        draft = vault_api.create_draft(self.root, scenario="inbox_batch", intent="Shared batch", approval_mode="interactive")
        did = draft["draftId"]
        with patch.object(inbox_activity, "_folder_dates", return_value={note: datetime(2026, 12, 12, 9, tzinfo=timezone.utc)}):
            w1 = vault_api.prepare_inbox_draft_chunk(self.root, draft_id=did, generation=0, path="Inbox/shared_batch.md", window_size=2)
            vault_api.apply_inbox_draft_chunk(
                self.root, draft_id=did, generation=0, chunk_id=w1["chunkId"],
                actions=[{"kind": "context", "lines": [1, 2]}],
            )
            w2 = vault_api.prepare_inbox_draft_chunk(self.root, draft_id=did, generation=1, path="Inbox/shared_batch.md", window_size=2)
            p_code = next(p["code"] for p in w2["projects"] if p["title"] == "Выпуск атласа маршрутов")
            vault_api.apply_inbox_draft_chunk(
                self.root, draft_id=did, generation=1, chunk_id=w2["chunkId"],
                actions=[
                    {"kind": "project_event", "target": p_code, "line": 3, "anchor": "матовую бумагу",
                     "date": "2026-12-11", "text": "Согласовали матовую бумагу."},
                    {"kind": "context", "line": 4, "anchor": "последней строки"},
                ],
            )
        val = vault_api.validate_draft(self.root, did, 2, persist=True)
        self.assertTrue(val["ok"])
        self.assertFalse(val["private"])
        committed = vault_api.commit_draft(
            self.root, did, review_revision=val["reviewRevision"],
            request_id="shared-ib-1", interactive_confirmed=True, actor="manual", interface="cli",
        )
        op_id = committed["opId"]

        # CLI / MCP ops_show and ops_undo use personal=False; shared inbox_batch must NOT be misclassified private
        shown = vault_api.ops_show(self.root, op_id, personal=False)
        self.assertFalse(shown["operation"]["private"])
        self.assertTrue(shown["canUndo"], shown)

        u_prev = vault_api.ops_undo(self.root, op_id, personal=False)
        self.assertFalse(u_prev["private"])
        self.assertTrue(u_prev["canUndo"], u_prev)
        self.assertTrue(u_prev["originalPreserved"])

    def test_private_draft_redacts_validation_and_review_items_in_show_and_diff(self) -> None:
        """show_draft(personal=False) and diff_draft(personal=False) must redact validation and reviewItems."""
        plan_svc = Planning(self.root)
        plan = plan_svc.create_plan("Закрытый план приватности")
        stamp = datetime(2026, 12, 14, 10, tzinfo=timezone.utc)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return stamp.astimezone(tz)

        with patch("second_brain.planning.cycles.datetime", Clock):
            Cycles(self.root).close(plan["id"], Cycles(self.root).preview(plan["id"])["revision"])

        person_rel = f"People/{next((self.root / 'People').glob('*.md')).name}"
        d = vault_api.create_draft(self.root, scenario="weekly_review", intent="Секретное имя Дарья Миронова")
        did = d["draftId"]
        rel = "Reports/Collections/Weekly/Секретный выпуск.md"
        raw = (
            f"---\ntype: weekly_review\nschema_version: 1\nid: sec-issue-1\ntitle: Секретный выпуск\n"
            f"plan_id: {plan['id']}\nperiod_start: 2026-12-07\nperiod_end: 2026-12-13\ntimezone: UTC\n---\n"
            f"# Секретный выпуск\n\nСм. [контакт](../../{person_rel}).\n"
        ).encode("utf-8")
        draft_store.stage_generation(
            self.root, did, expected_generation=0,
            entries=[{"rel_path": rel, "record_kind": "weekly_review", "record_id": "sec-issue-1",
                      "action": "create", "before_bytes": None, "after_bytes": raw, "private": True}],
            guards=[{"guard_type": "source_revision", "rel_path": person_rel, "expected": {"path": person_rel, "sha256": "deadbeef"}}],
            base_versions={rel: None}, claimed_ids=["sec-issue-1", rel],
            summary="Секретный выпуск Дарья Миронова", target_key="sec-issue-1",
            scope={"relPath": rel, "issueId": "sec-issue-1"}, private=True,
            review_items=[{
                "item_kind": "question", "status": "open",
                "title": "Спросить Дарья Миронова про личное",
                "details": {"personPath": person_rel},
            }],
        )
        vault_api.validate_draft(self.root, did, 1, persist=True, personal=False)

        shown = json.dumps(vault_api.show_draft(self.root, did, personal=False), ensure_ascii=False)
        diffed = json.dumps(vault_api.diff_draft(self.root, did, personal=False), ensure_ascii=False)
        for payload in (shown, diffed):
            for secret in ("Дарья", "Миронова", "People/", "Спросить"):
                self.assertNotIn(secret, payload)

    def test_post_staging_visibility_revocation_redacts_draft_reads(self) -> None:
        """Draft staged before personal fact revocation must redact across list/show/diff/validate(personal=False)."""
        ws = vault_api.Workspace(self.root)
        dir_id = str(next(r["id"] for r in ws.overview()["records"] if r.get("type") == "direction"))
        note = self.root / "Inbox/Личная заметка.md"
        raw = "# Личная встреча\n\nОбщая строка.\nЛичная строка о здоровье.\n".encode("utf-8")
        note.write_bytes(raw)
        digest = _sha256(raw)

        draft = vault_api.create_draft(self.root, scenario="inbox_batch", intent="Разбор Личная заметка")
        did = draft["draftId"]
        w1 = vault_api.prepare_inbox_draft_chunk(self.root, draft_id=did, generation=0, path="Inbox/Личная заметка.md", window_size=10)
        vault_api.apply_inbox_draft_chunk(
            self.root, draft_id=did, generation=0, chunk_id=w1["chunkId"],
            actions=[{"kind": "context", "lines": list(range(1, len(w1["lines"]) + 1))}],
        )

        # Revoke visibility by recording a personal observation on line 4 in People/
        inbox_api.Inbox(self.root).process_person(
            note, raw, digest, {"new": True, "name": "Секретный Контакт"},
            [{"kind": "observation", "direction": dir_id, "visibility": "personal",
              "line": 4, "text": "Личная строка о здоровье."}],
        )

        val = vault_api.validate_draft(self.root, did, 1, persist=True, personal=False)
        self.assertTrue(val["private"])
        for label, obj in (
            ("validate", val),
            ("list", vault_api.list_drafts(self.root, personal=False)),
            ("show", vault_api.show_draft(self.root, did, personal=False)),
            ("diff", vault_api.diff_draft(self.root, did, personal=False)),
        ):
            payload = json.dumps(obj, ensure_ascii=False)
            for secret in ("Личная заметка", "Личная строка", digest):
                self.assertNotIn(secret, payload, f"Leak of {secret!r} in {label}(personal=False)")


if __name__ == "__main__":
    unittest.main()
