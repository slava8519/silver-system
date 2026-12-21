from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import op_log_db, schedule_store, storage
from second_brain.inbox import api as inbox_api
from second_brain.people.api import Teams
from second_brain.vault import api as vault_api
from second_brain.vault import egress_policy


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class EgressPolicyTests(unittest.TestCase):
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

    def _enable_opt_in(
        self,
        *,
        allow_general_inbox: bool = False,
        tagged_sources: list[str] | None = None,
        recipients: list[str] | None = None,
        allow_external: bool = True,
    ) -> dict:
        recs = ["codex-worker"] if recipients is None else recipients
        return vault_api.write_schedule_policy(self.root, {
            "schema_version": 1,
            "type": "schedule_policy",
            "egress_mode": "opt_in",
            "timezone": "UTC",
            "allow_general_inbox": allow_general_inbox,
            "tagged_sources": tagged_sources or [],
            "opt_in_recipients": recs,
            "jobs": {"nightly-inbox": {"enabled": True, "allow_external": allow_external, "recipient": recs[0] if recs else None}},
        })

    def test_evaluate_egress_runs_before_context_and_local_only_overrides_opt_in(self) -> None:
        (self.root / "Inbox/clean.md").write_text("# Заметка\nОткрытый текст.\n", encoding="utf-8")

        # 1. Absent Settings/Schedule.md -> local_only, sanitize_inbox_context NEVER called
        with patch.object(egress_policy, "sanitize_inbox_context", wraps=egress_policy.sanitize_inbox_context) as san_spy:
            res_default = vault_api.schedule_run(self.root, job="nightly-inbox")
        self.assertEqual(san_spy.call_count, 0)
        self.assertEqual(res_default["bytesOutbound"], 0)
        self.assertEqual(res_default["mode"], "local_only")

        # 2. local_only overrides per-job allow_external, allow_general_inbox, tagged_sources, and recipients
        local_pol = {
            "schema_version": 1, "type": "schedule_policy", "policy_version": 1,
            "egress_mode": "local_only", "timezone": "UTC",
            "allow_general_inbox": True, "tagged_sources": ["Inbox"],
            "opt_in_recipients": ["codex-worker"],
            "jobs": {"nightly-inbox": {"enabled": True, "allow_external": True, "recipient": "codex-worker"}},
        }
        ev = vault_api.evaluate_egress(self.root, job="nightly-inbox", sources=["Inbox/clean.md"], require_external=True, policy=local_pol)
        self.assertFalse(ev["allowed"])
        self.assertEqual(ev["effectiveMode"], "local_only")
        self.assertEqual(ev["reason"], "local_only_policy")
        self.assertEqual(ev["diagnosticReason"], "refused_egress")

        # 3. Unknown/invalid egress_mode ("standard") fails closed
        (self.root / "Settings/Schedule.md").write_text(
            "---\nschema_version: 1\ntype: schedule_policy\negress_mode: standard\n---\n", encoding="utf-8",
        )
        ev_std = vault_api.evaluate_egress(self.root, job="nightly-inbox", sources=["Inbox/clean.md"], require_external=True)
        self.assertFalse(ev_std["allowed"])
        self.assertEqual(ev_std["effectiveMode"], "local_only")
        self.assertEqual(ev_std["reason"], "policy_invalid")

    def test_privacy_barrier_personal_false_and_mixed_indivisible_documents(self) -> None:
        self._enable_opt_in(allow_general_inbox=True)
        teams = Teams(self.root)
        owner = teams.create_person("Сергей Личный", request_id="eg-own-1")
        teams.set_context(revision=teams.context()["revision"], owner=owner["id"])

        # Private paths (People/*, Settings/Owner.md) blocked without reading
        ev_people = vault_api.evaluate_egress(
            self.root, job="nightly-inbox",
            sources=["People/Сергей Личный.md", "Settings/Owner.md"],
            require_external=True,
        )
        self.assertFalse(ev_people["allowed"])
        self.assertTrue(all(item["path"] == "[redacted_private]" for item in ev_people["excludedSources"]))

        # Mixed indivisible docs: #local-only tag, private comment, frontmatter local_only, wikilink to People/
        mixed_cases = {
            "Inbox/tag_local.md": "# Заметка\nОткрытый абзац и #local-only хвост.\n",
            "Inbox/comment_priv.md": "# Заметка\nТекст <!-- local-only --> детали.\n",
            "Inbox/fm_local.md": "---\nlocal_only: true\n---\n# Заметка\nТекст.\n",
            "Inbox/fm_pers.md": "---\nvisibility: personal\n---\n# Заметка\nТекст.\n",
            "Inbox/ref_people.md": f"# Заметка\nСвязано с [[{owner['path'].removesuffix('.md')}]].\n",
        }
        for rel, content in mixed_cases.items():
            (self.root / rel).write_text(content, encoding="utf-8")
            with self.subTest(rel=rel):
                ev_m = vault_api.evaluate_egress(self.root, job="nightly-inbox", sources=[rel], require_external=True)
                self.assertFalse(ev_m["allowed"])
                self.assertEqual(ev_m["approvedSources"], [])
                self.assertEqual(len(ev_m["excludedSources"]), 1)

        # Clean doc sanitization enforces personal=False and excludes owner secrets
        clean_raw = b"# Clean\nSafe note.\n"
        san = egress_policy.sanitize_inbox_context(self.root, "Inbox/clean.md", clean_raw)
        self.assertIs(san["personal"], False)
        self.assertNotIn("Сергей Личный", json.dumps(san, ensure_ascii=False))

    def test_nightly_inbox_mode_a_local_deterministic_arrivals_dedup_and_attention(self) -> None:
        raw_new = b"# Meeting 1\nAgenda details.\n"
        sha_new = _sha256(raw_new)
        (self.root / "Inbox/new_meeting.md").write_text(raw_new.decode("utf-8"), encoding="utf-8")

        raw_dup = b"# Already archived\nOld notes.\n"
        sha_dup = _sha256(raw_dup)
        (self.root / "Inbox/dup_copy.md").write_bytes(raw_dup)
        orig_p = self.root / f"Sources/Originals/{sha_dup}.md"
        orig_p.parent.mkdir(parents=True, exist_ok=True)
        orig_p.write_bytes(raw_dup)

        res = vault_api.schedule_run(self.root, job="nightly-inbox")
        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["mode"], "local_only")
        self.assertEqual(res["bytesOutbound"], 0)
        self.assertEqual(res["registeredArrivals"], ["Inbox/new_meeting.md"])
        self.assertTrue((self.root / f"Sources/Arrivals/{sha_new}.md").is_file())
        self.assertFalse((self.root / f"Sources/Arrivals/{sha_dup}.md").exists())
        self.assertTrue(any(s["path"] == "Inbox/dup_copy.md" and s["reason"] == "duplicate_original" for s in res["skipped"]))

        # Exactly 1 op_id created and 0 egress_audit rows
        self.assertEqual(vault_api.ops_list(self.root)["total"], 1)
        self.assertEqual(vault_api.list_egress_audit(self.root)["total"], 0)

        # Attention surfaces unprocessed/arrival_registered and duplicate items
        att = vault_api.overview_attention(self.root)
        ni = att["nightlyInbox"]
        self.assertEqual(ni["unprocessedCount"], 1)
        self.assertEqual(ni["duplicateCount"], 1)
        statuses = {it["path"]: it["status"] for it in ni["items"]}
        self.assertEqual(statuses["Inbox/new_meeting.md"], "arrival_registered")
        self.assertEqual(statuses["Inbox/dup_copy.md"], "duplicate_original")
        self.assertEqual(vault_api.check_vault(self.root)["status"], "ok")

    def test_nightly_inbox_mode_b_opt_in_tagged_general_revocation_and_minimal_audit(self) -> None:
        # Sub-option (a): tagged_sources only (allow_general_inbox=False)
        (self.root / "Inbox/Approved/sync.md").parent.mkdir(parents=True, exist_ok=True)
        (self.root / "Inbox/Approved/sync.md").write_text("# Sync\nPublic release status.\n", encoding="utf-8")
        (self.root / "Inbox/general.md").write_text("# General\nUnlisted inbox note.\n", encoding="utf-8")
        (self.root / "Inbox/secret_note.md").write_text("# Secret\nPrivate #local-only line.\n", encoding="utf-8")

        self._enable_opt_in(allow_general_inbox=False, tagged_sources=["Inbox/Approved"])
        ev_cross = vault_api.evaluate_egress(
            self.root, job="nightly-inbox",
            sources=["Inbox/Approved/sync.md", "Inbox/general.md"],
            require_external=True,
        )
        self.assertTrue(ev_cross["allowed"])
        self.assertTrue(ev_cross["incompleteCoverage"])
        self.assertIsNotNone(ev_cross["coverageWarning"])
        self.assertEqual([s["path"] for s in ev_cross["approvedSources"]], ["Inbox/Approved/sync.md"])
        self.assertEqual([s["path"] for s in ev_cross["excludedSources"]], ["Inbox/general.md"])

        ev_strict = vault_api.evaluate_egress(
            self.root, job="nightly-inbox",
            sources=["Inbox/Approved/sync.md", "Inbox/general.md"],
            require_external=True, require_all_sources=True,
        )
        self.assertFalse(ev_strict["allowed"])

        # Pre-send re-verification halts immediately on policy revocation
        vault_api.write_schedule_policy(self.root, {
            "schema_version": 1, "type": "schedule_policy", "egress_mode": "local_only", "timezone": "UTC",
        })
        revoked = vault_api.reverify_egress_before_send(
            self.root, ev_cross, job="nightly-inbox", sources=["Inbox/Approved/sync.md"],
        )
        self.assertFalse(revoked["allowed"])
        self.assertTrue(revoked["halted"])
        self.assertTrue(revoked["revoked"])

        # Halted pre-send inside schedule_run creates 0 drafts and 0 egress_audit rows
        self._enable_opt_in(allow_general_inbox=True)
        with patch("second_brain.vault.egress_policy.reverify_egress_before_send", return_value={**revoked, "halted": True, "allowed": False}):
            halted_run = vault_api.schedule_run(self.root, job="nightly-inbox")
        self.assertEqual(halted_run["status"], "refused_egress")
        self.assertEqual(vault_api.list_drafts(self.root)["total"], 0)
        self.assertEqual(vault_api.list_egress_audit(self.root)["total"], 0)

        # Sub-option (b): allow_general_inbox=True + local pre-filter succeeds for clean notes, skips #local-only, writes minimal audit
        self._enable_opt_in(allow_general_inbox=True, recipients=["secret-recipient@ext.example"])
        ok_opt = vault_api.schedule_run(self.root, job="nightly-inbox")
        self.assertEqual(ok_opt["status"], "draft_created")
        self.assertEqual(len(ok_opt["draftIds"]), 2)
        self.assertTrue(any(s["path"] == "Inbox/secret_note.md" and s["reason"] == "refused_egress" for s in ok_opt["skipped"]))

        audit = vault_api.list_egress_audit(self.root)
        self.assertEqual(audit["total"], 2)
        audit_dump = json.dumps(audit, ensure_ascii=False)
        for forbidden in ("Public release status", "Unlisted inbox note", "secret-recipient@ext.example", "Сергей", "Secret"):
            self.assertNotIn(forbidden, audit_dump)
        for row in audit["items"]:
            self.assertEqual(set(row.keys()), {"auditId", "binding", "policyVersion", "target", "timestamp", "recipientCategory", "byteVolume"})
            self.assertGreater(row["byteVolume"], 0)

    def test_settings_schedule_md_schema_validation_in_check_vault(self) -> None:
        # Valid Settings/Schedule.md passes check_vault
        self._enable_opt_in(allow_general_inbox=False, tagged_sources=["Directions"])
        self.assertEqual(vault_api.check_vault(self.root)["status"], "ok")

        # Invalid schema_version / unknown key / invalid egress_mode flagged by check_vault
        sched = self.root / "Settings/Schedule.md"
        sched.write_text("---\nschema_version: 2\ntype: schedule_policy\negress_mode: standard\n---\n", encoding="utf-8")
        bad_chk = vault_api.check_vault(self.root)
        self.assertEqual(bad_chk["status"], "issues")
        self.assertTrue(any(i["code"] == "schedule_policy.invalid" for i in bad_chk["issues"]["items"]))

        # Symlink Settings/Schedule.md flagged as incomplete/unreadable
        sched.unlink()
        target = self.base / "target_sched.md"
        target.write_text("---\nschema_version: 1\ntype: schedule_policy\n---\n", encoding="utf-8")
        sched.symlink_to(target)
        sym_chk = vault_api.check_vault(self.root)
        self.assertEqual(sym_chk["status"], "incomplete")
        self.assertTrue(any(i["code"] == "schedule_policy.unreadable" for i in sym_chk["issues"]["items"]))


if __name__ == "__main__":
    unittest.main()
