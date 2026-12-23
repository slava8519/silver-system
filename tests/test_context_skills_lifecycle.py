"""CS2.C black-box lifecycle transitions, scope breakage, and crash-recovery tests (A09, A10)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import uuid

from second_brain.core import fs_ops, storage
from second_brain.people import api as people_api
from second_brain.personalization import api as p_api
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli
    from .context_skills_fixture import FIXED_NOW, build_context_skills_vault
else:
    from cli_test_helpers import run_cli
    from context_skills_fixture import FIXED_NOW, build_context_skills_vault


def _fixed_clock(moment_utc: str) -> type[datetime]:
    moment = datetime.strptime(moment_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> _Clock:
            dt = moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)  # type: ignore[arg-type]
            return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)

    return _Clock


def _binding_payload(
    skill_id: str,
    target: dict[str, object],
    *,
    condition: str = "Когда проверяем",
    valid_until: str | None = None,
    group: str = "g-main",
) -> dict[str, object]:
    bd: dict[str, object] = {
        "skillId": skill_id,
        "target": target,
        "coverage": "subtree",
        "operations": ["analyze"],
        "purpose": "owner",
        "match": "when",
        "condition": condition,
        "group": group,
        "order": 100,
    }
    if valid_until is not None:
        bd["validUntil"] = valid_until
    return bd


class ContextSkillsLifecycleTests(unittest.TestCase):
    def _apply(
        self,
        root: Path,
        payload: dict[str, object],
        *,
        expected_revision: str | None = None,
        now: str = FIXED_NOW,
    ) -> dict[str, object]:
        rev = expected_revision if expected_revision is not None else vault_api.context_owner_view(root, now=now)["revision"]
        return vault_api.context_apply_owner_action(root, payload, expected_revision=rev, now=now)

    def _seed_pair(self, root: Path, target: dict[str, object], *, title: str = "Методика А",
                   body: str = "Шаг 1.", valid_until: str | None = None) -> tuple[str, str]:
        bd = {
            "target": target, "coverage": "subtree", "operations": ["analyze"],
            "purpose": "owner", "match": "when", "condition": "Когда анализируем", "order": 50,
        }
        if valid_until is not None:
            bd["validUntil"] = valid_until
        res = self._apply(root, {"action": "save_pair", "skill": {"title": title, "body": body}, "binding": bd})
        affected = {row["kind"]: row["id"] for row in res["affected"]}
        return affected["context_skill"], affected["context_binding"]

    def _seed_proposal(
        self,
        root: Path,
        change: dict[str, object],
        *,
        now: str = FIXED_NOW,
        request_id: str | None = None,
    ) -> tuple[str, str]:
        with storage.write_lock(root):
            book = p_api.load_context_book(root, now=now)
            prev = p_api.context_preview_proposal(
                book, change=change, scope_resolver=lambda target: vault_api.context_target_chain(root, target),
            )
            req_id = request_id or str(uuid.uuid4())
            out = p_api.context_propose_change(
                book,
                change=change,
                revision=prev["revision"],
                request_id=req_id,
                scope_resolver=lambda target: vault_api.context_target_chain(root, target),
            )
            book.publish()
        return out["proposalId"], req_id

    def test_configure_save_binding_pause_resume_revoke_and_restore(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]

            cfg = self._apply(root, {"action": "configure", "enabled": False, "proposals": False})
            self.assertFalse(cfg["enabled"])
            self.assertFalse(cfg["proposals"])
            self.assertFalse((root / "Settings/State/preferences/control.json").exists())
            self._apply(root, {"action": "configure", "enabled": True, "proposals": True})

            sk_v1 = self._apply(root, {"action": "save_skill", "skill": {"title": "Навык 1", "body": "Версия 1"}})
            sid = sk_v1["affected"][0]["id"]
            self._apply(root, {"action": "save_skill", "skill": {"id": sid, "title": "Навык 1+", "body": "Версия 2"}})
            d1 = vault_api.context_owner_detail(root, sid, version=1, now=FIXED_NOW)
            d2 = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)
            self.assertEqual(d1["body"], "Версия 1")
            self.assertEqual(d2["version"], 2)
            self.assertEqual(d2["body"], "Версия 2")

            # Pause skill -> save_binding onto paused skill is allowed; binding keeps own active status
            self._apply(root, {"action": "pause", "id": sid})
            bd_res = self._apply(root, {"action": "save_binding", "binding": _binding_payload(sid, fx["targets"]["P"])})
            bid = bd_res["affected"][0]["id"]
            self.assertEqual(vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["status"], "active")
            self._apply(root, {"action": "resume", "id": sid})

            # Binding pause/resume & skill pause preserves binding's own status
            self._apply(root, {"action": "pause", "id": bid})
            self.assertEqual(vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["status"], "paused")
            self._apply(root, {"action": "resume", "id": bid})
            self.assertEqual(vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["status"], "active")

            # Revoked skill cannot resume and rejects save_binding
            self._apply(root, {"action": "revoke", "id": sid})
            self.assertEqual(vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["status"], "active")
            with self.assertRaisesRegex(ValueError, "invalid_transition"):
                self._apply(root, {"action": "resume", "id": sid})
            with self.assertRaisesRegex(ValueError, "invalid_transition"):
                self._apply(root, {"action": "save_binding", "binding": _binding_payload(sid, fx["targets"]["Q"])})

            # Restore revoked skill -> v3 active, old v1/v2 snapshots preserved
            restored = self._apply(root, {"action": "restore", "id": sid, "version": 1})
            self.assertEqual(restored["status"], "active")
            d3 = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)
            self.assertEqual(d3["version"], 3)
            self.assertEqual(d3["body"], "Версия 1")
            self.assertEqual([v["version"] for v in d3["versions"]], [1, 2, 3])
            self.assertTrue((root / f"Settings/Workflows/Context/Versions/{sid}/1.md").is_file())
            self.assertTrue((root / f"Settings/Workflows/Context/Versions/{sid}/2.md").is_file())

            # Restore on paused skill -> v4 stays paused
            self._apply(root, {"action": "pause", "id": sid})
            self._apply(root, {"action": "restore", "id": sid, "version": 2})
            d4 = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)
            self.assertEqual(d4["status"], "paused")
            self.assertEqual(d4["version"], 4)
            self.assertEqual(d4["body"], "Версия 2")
            self._apply(root, {"action": "resume", "id": sid})

            # Tampered (needs_review) skill rejects save_binding
            skill_md = root / f"Settings/Workflows/Context/Skills/{sid}.md"
            skill_md.write_bytes(skill_md.read_bytes().replace("Версия 2".encode("utf-8"), "Внешняя правка".encode("utf-8")))
            with self.assertRaisesRegex(ValueError, "needs_review"):
                self._apply(root, {"action": "save_binding", "binding": _binding_payload(sid, fx["targets"]["Q"])})
            self._apply(root, {"action": "reconcile", "id": sid, "mode": "return_approved"})

            # Expired validUntil requires new or cleared validUntil on restore
            _, exp_bid = self._seed_pair(root, fx["targets"]["Q"], title="Срочная", valid_until="2026-05-11T00:00:00Z")
            later = "2026-05-12T00:00:00Z"
            with patch("second_brain.personalization.context_model.datetime", _fixed_clock(later)):
                self.assertEqual(vault_api.context_owner_detail(root, exp_bid, now=later)["status"], "expired")
                with self.assertRaisesRegex(ValueError, "invalid_fields"):
                    self._apply(root, {"action": "restore", "id": exp_bid, "version": 1}, now=later)
                self._apply(root, {"action": "restore", "id": exp_bid, "version": 1, "validUntil": "2026-06-01T00:00:00Z"}, now=later)
                self.assertEqual(vault_api.context_owner_detail(root, exp_bid, now=later)["status"], "active")
                self._apply(root, {"action": "restore", "id": exp_bid, "version": 1, "validUntil": None}, now=later)
                self.assertNotIn("validUntil", vault_api.context_owner_detail(root, exp_bid, now=later)["fields"])

    def test_reconcile_accept_edit_return_approved_and_confirm_scope(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, bid = self._seed_pair(root, fx["targets"]["P"], title="Сверка", body="Исходный текст")

            # accept_edit on paused keeps paused; on revoked keeps revoked
            skill_md = root / f"Settings/Workflows/Context/Skills/{sid}.md"
            self._apply(root, {"action": "pause", "id": sid})
            skill_md.write_bytes(skill_md.read_bytes().replace("Исходный текст".encode("utf-8"), "Правка на паузе".encode("utf-8")))
            self._apply(root, {"action": "reconcile", "id": sid, "mode": "accept_edit"})
            d_paused = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)
            self.assertEqual((d_paused["status"], d_paused["version"], d_paused["body"]), ("paused", 2, "Правка на паузе"))

            self._apply(root, {"action": "revoke", "id": sid})
            skill_md.write_bytes(skill_md.read_bytes().replace("Правка на паузе".encode("utf-8"), "Правка при отзыве".encode("utf-8")))
            self._apply(root, {"action": "reconcile", "id": sid, "mode": "accept_edit"})
            d_rev = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)
            self.assertEqual((d_rev["status"], d_rev["version"], d_rev["body"]), ("revoked", 3, "Правка при отзыве"))
            self._apply(root, {"action": "restore", "id": sid, "version": 3})

            # return_approved restores snapshot bytes without bumping version
            bind_md = root / f"Settings/Workflows/Context/Bindings/{bid}.md"
            approved_bytes = bind_md.read_bytes()
            bind_md.write_bytes(approved_bytes.replace(b'"order": 50', b'"order": 77').replace(b"order: 50", b"order: 77"))
            self.assertEqual(vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["status"], "needs_review")
            self._apply(root, {"action": "reconcile", "id": bid, "mode": "return_approved"})
            self.assertEqual(bind_md.read_bytes(), approved_bytes)
            d_ret = vault_api.context_owner_detail(root, bid, now=FIXED_NOW)
            self.assertEqual((d_ret["status"], d_ret["version"]), ("active", 1))

            # Re-parent project P from IT to Home -> needs_review until confirm_scope (version unchanged)
            proj_path = storage.find_record(root, fx["ids"]["P"])
            proj_rec = storage.read_record(proj_path)
            storage.edit(root, fx["ids"]["P"], proj_rec["revision"], {"direction": fx["ids"]["Home"]})
            self.assertEqual(vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["status"], "needs_review")
            self._apply(root, {"action": "reconcile", "id": bid, "mode": "confirm_scope"})
            d_conf = vault_api.context_owner_detail(root, bid, now=FIXED_NOW)
            self.assertEqual((d_conf["status"], d_conf["version"]), ("active", 1))
            self.assertEqual(vault_api.context_check(root)["status"], "ok")

    def test_proposals_accept_reject_and_forget_with_fork_and_rebind(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]

            # Accept save_pair proposal
            pid_pair, req_pair = self._seed_proposal(root, {
                "action": "save_pair",
                "skill": {"title": "Предложенный", "body": "Текст предложения"},
                "binding": {"target": fx["targets"]["P"], "coverage": "self", "operations": ["analyze"], "match": "always"},
            })
            self.assertEqual(vault_api.context_owner_proposals(root, now=FIXED_NOW)["total"], 1)
            acc = self._apply(root, {"action": "accept", "id": pid_pair})
            self.assertEqual(acc["status"], "accepted")
            a_id = next(r["id"] for r in acc["affected"] if r["kind"] == "context_skill")
            b_keep_id = next(r["id"] for r in acc["affected"] if r["kind"] == "context_binding")

            # Reject works even when base skill is stale AND proposal card was tampered
            a_rev = vault_api.context_owner_detail(root, a_id, now=FIXED_NOW)["revision"]
            pid_edit, _ = self._seed_proposal(root, {
                "action": "save_skill",
                "skill": {"id": a_id, "revision": a_rev, "title": "Правка А", "body": "Новое тело"},
            })
            self._apply(root, {"action": "save_skill", "skill": {"id": a_id, "title": "Правка владельца", "body": "Тело v2"}})
            prop_md = root / f"Settings/Workflows/Context/Proposals/{pid_edit}.md"
            prop_md.write_bytes(prop_md.read_bytes().replace("Новое тело".encode("utf-8"), "Испорченный текст".encode("utf-8")))
            rej = self._apply(root, {"action": "reject", "id": pid_edit})
            self.assertEqual(rej["status"], "rejected")

            # Fork binding off A onto B, and rebind a second binding from A to C, then forget A
            b_rebind_res = self._apply(root, {"action": "save_binding", "binding": _binding_payload(a_id, fx["targets"]["Q"])})
            b_rebind_id = b_rebind_res["affected"][0]["id"]
            c_id = self._apply(root, {"action": "save_skill", "skill": {"title": "Навык C", "body": "Тело C"}})["affected"][0]["id"]

            fork_res = self._apply(root, {"action": "fork", "id": b_keep_id, "skill": {"title": "Копия B", "body": "Тело B"}})
            b_fork_skill_id = next(r["id"] for r in fork_res["affected"] if r["kind"] == "context_skill")
            self.assertEqual(vault_api.context_owner_detail(root, b_fork_skill_id, now=FIXED_NOW)["origin"], "owner_fork")
            self._apply(root, {"action": "save_binding", "binding": {"id": b_rebind_id, **_binding_payload(c_id, fx["targets"]["Q"])}})

            # Also seed an extra binding on A + proposal referencing A so forget deletes those and leaves B/C intact
            _, b_drop_id = self._seed_pair(root, fx["targets"]["Home"], title="Временный")
            b_drop_bind_only = self._apply(root, {"action": "save_binding", "binding": _binding_payload(a_id, fx["targets"]["Trip"])})["affected"][0]["id"]
            _, req_drop = self._seed_proposal(root, {
                "action": "save_binding",
                "binding": _binding_payload(a_id, fx["targets"]["Sample"], condition="Проба"),
            })
            self.assertTrue((root / f"Settings/Workflows/Context/Versions/{a_id}").is_dir())

            forget_res = self._apply(root, {"action": "forget", "id": a_id})
            self.assertIn(a_id, forget_res["forgotten"])
            self.assertIn(b_drop_bind_only, forget_res["forgotten"])
            self.assertFalse((root / f"Settings/Workflows/Context/Versions/{a_id}").exists())
            self.assertFalse((root / f"Settings/Workflows/Context/Versions/{b_drop_bind_only}").exists())
            self.assertFalse((root / f"Settings/Workflows/Context/Skills/{a_id}.md").exists())
            with self.assertRaisesRegex(ValueError, "missing"):
                vault_api.context_owner_detail(root, a_id, now=FIXED_NOW)

            # Receipt for forgotten proposal referencing A and save_pair pid_pair already deleted by forget(a_id) (CS-07)
            self.assertIn(pid_pair, forget_res["forgotten"])
            self.assertFalse((root / f"Settings/Workflows/Context/Proposals/{pid_pair}.md").exists())
            self.assertFalse((root / f"Settings/State/preferences/context/{pid_pair}.json").exists())
            book = p_api.load_context_book(root, now=FIXED_NOW)
            self.assertEqual(p_api.context_read_receipt(book, request_id=req_drop)["status"], "gone")
            self.assertEqual(p_api.context_read_receipt(book, request_id=req_pair)["status"], "gone")

            # Forked and rebound bindings remain active; v1 snapshot referencing A is anonymized without renumbering
            for kept_bid in (b_keep_id, b_rebind_id):
                detail = vault_api.context_owner_detail(root, kept_bid, now=FIXED_NOW)
                self.assertEqual(detail["status"], "active")
                self.assertEqual(detail["version"], 2)
                self.assertEqual(detail["versions"][0], {"version": 1, "digest": None, "unavailable": True})
                self.assertEqual(detail["versions"][1]["version"], 2)
                self.assertFalse((root / f"Settings/Workflows/Context/Versions/{kept_bid}/1.md").exists())
                with self.assertRaisesRegex(ValueError, "gone"):
                    vault_api.context_owner_detail(root, kept_bid, version=1, now=FIXED_NOW)
                with self.assertRaisesRegex(ValueError, "invalid_transition"):
                    self._apply(root, {"action": "restore", "id": kept_bid, "version": 1})
            self.assertEqual(vault_api.context_check(root)["status"], "ok")
            self._apply(root, {"action": "forget", "id": b_drop_id})

    def test_lifecycle_archive_delete_and_merge_mark_broken_scope_atomically(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, bid_p = self._seed_pair(root, fx["targets"]["P"], title="Жизненный цикл")
            bid_q = self._apply(root, {"action": "save_binding", "binding": _binding_payload(sid, fx["targets"]["Q"])})["affected"][0]["id"]
            bid_q_rev = self._apply(root, {"action": "save_binding", "binding": _binding_payload(sid, fx["targets"]["Q"], group="g-rev")})["affected"][0]["id"]
            self._apply(root, {"action": "revoke", "id": bid_q_rev})
            bid_person = self._apply(root, {"action": "save_binding", "binding": _binding_payload(sid, fx["targets"]["person_namesake"])})["affected"][0]["id"]

            # Archive Q -> bid_q becomes brokenScope=True / needs_review; revoked bid_q_rev stays revoked
            q_rev = vault_api.Workspace(root).get_record(fx["ids"]["Q"])["revision"]
            vault_api.archive_record(root, fx["ids"]["Q"], q_rev, force=True)
            d_q = vault_api.context_owner_detail(root, bid_q, now=FIXED_NOW)
            self.assertEqual((d_q["status"], d_q["brokenScope"]), ("needs_review", True))
            self.assertEqual(vault_api.context_owner_detail(root, bid_q_rev, now=FIXED_NOW)["status"], "revoked")

            # Delete P -> bid_p marked brokenScope=True; recreating card with exact same ID stays needs_review until confirm_scope
            p_path = storage.find_record(root, fx["ids"]["P"])
            p_raw = p_path.read_bytes()
            p_rev = vault_api.Workspace(root).get_record(fx["ids"]["P"])["revision"]
            vault_api.delete_record(root, fx["ids"]["P"], p_rev, force=True)
            d_p = vault_api.context_owner_detail(root, bid_p, now=FIXED_NOW)
            self.assertEqual((d_p["status"], d_p["brokenScope"]), ("needs_review", True))

            p_path.write_bytes(p_raw)  # Recreate same ID on disk
            self.assertEqual(vault_api.context_owner_detail(root, bid_p, now=FIXED_NOW)["status"], "needs_review")
            self._apply(root, {"action": "reconcile", "id": bid_p, "mode": "confirm_scope"})
            d_p_fixed = vault_api.context_owner_detail(root, bid_p, now=FIXED_NOW)
            self.assertEqual((d_p_fixed["status"], d_p_fixed["brokenScope"]), ("active", False))

            # Merge person_namesake into person_a -> dry_run keeps active; live merge marks brokenScope=True
            keep_rev = people_api.resolve_context_target(root, "person", fx["ids"]["person_a"])["revision"]
            merge_rev = people_api.resolve_context_target(root, "person", fx["ids"]["person_namesake"])["revision"]
            vault_api.merge_people(root, fx["ids"]["person_a"], fx["ids"]["person_namesake"], keep_rev, merge_rev, dry_run=True)
            self.assertEqual(vault_api.context_owner_detail(root, bid_person, now=FIXED_NOW)["status"], "active")
            vault_api.merge_people(root, fx["ids"]["person_a"], fx["ids"]["person_namesake"], keep_rev, merge_rev)
            d_per = vault_api.context_owner_detail(root, bid_person, now=FIXED_NOW)
            self.assertEqual((d_per["status"], d_per["brokenScope"]), ("needs_review", True))

    def test_fault_injection_crash_recovery_and_concurrent_stale_revision(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, bid = self._seed_pair(root, fx["targets"]["P"], title="Надёжный", body="Версия 1")
            before_files = {
                p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted(root.rglob("*"))
                if p.is_file() and (
                    p.relative_to(root).parts[:2] == ("Settings", "Workflows")
                    or p.relative_to(root).parts[:4] == ("Settings", "State", "preferences", "context")
                )
            }

            real_replace = storage.replace_bytes
            rev_before = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            update_payload = {"action": "save_skill", "skill": {"id": sid, "title": "Надёжный v2", "body": "Версия 2"}}

            # Interrupt at each write phase: Markdown, Version, State, control.json
            markers = ("/Skills/", "/Versions/", "/preferences/context/" + sid, "control.json")
            for marker in markers:
                def _fail_at(target: Path, old: bytes | None, new: bytes, _m: str = marker) -> None:
                    if _m in target.as_posix():
                        raise OSError(f"simulated crash on {_m}")
                    real_replace(target, old, new)

                with self.subTest(phase=marker, mode="immediate_rollback"):
                    with patch.object(storage, "replace_bytes", _fail_at), self.assertRaises(OSError):
                        self._apply(root, update_payload, expected_revision=rev_before)
                    self.assertFalse(storage.tx_journal(root).exists())
                    self.assertEqual(vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["body"], "Версия 1")

                # Hard crash before recover_files runs: pending journal hides uncommitted writes, then recover_transaction cleans up
                with self.subTest(phase=marker, mode="pending_journal_recover"):
                    with patch.object(storage, "replace_bytes", _fail_at), patch.object(fs_ops, "recover_files"):
                        with self.assertRaises(OSError):
                            self._apply(root, update_payload, expected_revision=rev_before)
                    if storage.tx_journal(root).exists():
                        self.assertEqual(vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["body"], "Версия 1")
                        self.assertEqual(vault_api.context_check(root)["status"], "ok")
                        storage.recover_transaction(root)
                    self.assertFalse(storage.tx_journal(root).exists())
                    self.assertEqual(vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["version"], 1)

            after_files = {
                p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted(root.rglob("*"))
                if p.is_file() and (
                    p.relative_to(root).parts[:2] == ("Settings", "Workflows")
                    or p.relative_to(root).parts[:4] == ("Settings", "State", "preferences", "context")
                )
            }
            self.assertEqual(before_files, after_files)

            # Concurrent writers sharing rev_before: first succeeds, second hits stale_revision
            res_ok = self._apply(root, update_payload, expected_revision=rev_before)
            self.assertEqual(res_ok["affected"][0]["version"], 2)
            with self.assertRaisesRegex(ValueError, "stale_revision"):
                self._apply(root, {"action": "pause", "id": bid}, expected_revision=rev_before)
            self.assertEqual(vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["status"], "active")

    def test_proposal_evidence_drift_dedup_receipts_and_owner_validation(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, _ = self._seed_pair(root, fx["targets"]["P"], title="Основа", body="Текст v1")
            sid_rev = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["revision"]

            # a1) Skill body updated v1 -> v2 invalidates save_binding proposal evidenceFingerprint
            pid_bind_stale, _ = self._seed_proposal(root, {
                "action": "save_binding",
                "binding": _binding_payload(sid, fx["targets"]["Q"], condition="Новая привязка"),
            })
            # a2) Adding a binding onto a skill invalidates save_skill proposal evidenceFingerprint
            sid2 = self._apply(root, {"action": "save_skill", "skill": {"title": "Навык 2", "body": "Тело"}})["affected"][0]["id"]
            sid2_rev = vault_api.context_owner_detail(root, sid2, now=FIXED_NOW)["revision"]
            pid_skill_stale, _ = self._seed_proposal(root, {
                "action": "save_skill",
                "skill": {"id": sid2, "revision": sid2_rev, "title": "Навык 2+", "body": "Тело 2"},
            })
            self._apply(root, {"action": "save_skill", "skill": {"id": sid, "title": "Основа", "body": "Текст v2"}})
            self._apply(root, {"action": "save_binding", "binding": _binding_payload(sid2, fx["targets"]["Q"], group="g-extra")})
            for pid in (pid_bind_stale, pid_skill_stale):
                with self.assertRaisesRegex(ValueError, "stale_revision"):
                    self._apply(root, {"action": "accept", "id": pid})

            # a3) Parent direction change on P invalidates save_binding & save_pair evidenceFingerprint
            pid_dir_bind, _ = self._seed_proposal(root, {
                "action": "save_binding",
                "binding": _binding_payload(sid, fx["targets"]["P"], group="g-dir-b"),
            })
            pid_dir_pair, _ = self._seed_proposal(root, {
                "action": "save_pair",
                "skill": {"title": "Пара", "body": "Тело пары"},
                "binding": {"target": fx["targets"]["P"], "coverage": "self", "operations": ["analyze"], "match": "always"},
            })
            proj_rec = storage.read_record(storage.find_record(root, fx["ids"]["P"]))
            storage.edit(root, fx["ids"]["P"], proj_rec["revision"], {"direction": fx["ids"]["Home"]})
            for pid in (pid_dir_bind, pid_dir_pair):
                with self.assertRaisesRegex(ValueError, "stale_revision"):
                    self._apply(root, {"action": "accept", "id": pid})

            # b) Deduplicated requestId receipts both transition to accepted / rejected
            for mode, expected_st in (("accept", "accepted"), ("reject", "rejected")):
                chg = {
                    "action": "save_pair",
                    "skill": {"title": f"Дедуп {mode}", "body": "Тело дедупа"},
                    "binding": {"target": fx["targets"]["Q"], "coverage": "self", "operations": ["analyze"], "match": "always"},
                }
                pid_d, req1 = self._seed_proposal(root, chg)
                pid_d2, req2 = self._seed_proposal(root, chg)
                self.assertEqual(pid_d, pid_d2)
                self.assertNotEqual(req1, req2)
                self._apply(root, {"action": mode, "id": pid_d})
                receipts = p_api.load_context_book(root, now=FIXED_NOW).control["receipts"]
                self.assertEqual(receipts[req1]["status"], expected_st)
                self.assertEqual(receipts[req2]["status"], expected_st)

            # d) Strict payload key & field validation + context_owner_apply alias
            rev_now = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            bad_payloads: list[dict[str, object]] = [
                {"action": "configure", "enabled": True, "proposals": True, "withoutPersonalization": True},
                {"action": "save_skill", "skill": {"title": "Без ID", "body": "Т", "revision": sid_rev}},
                {"action": "save_binding", "binding": {"skillId": sid, "target": fx["targets"]["Q"], "operations": ["analyze"], "match": "always", "revision": sid_rev}},
                {"action": "restore", "id": sid, "version": 1, "validUntil": "2026-06-01T00:00:00Z"},
                {"action": "restore", "id": sid, "version": 1, "validUntil": None},
            ]
            for bad in bad_payloads:
                with self.subTest(bad=bad["action"]), self.assertRaisesRegex(ValueError, "invalid_fields"):
                    vault_api.context_owner_apply(root, bad, rev_now, now=FIXED_NOW)

            with self.assertRaisesRegex(ValueError, "stale_revision"):
                vault_api.context_owner_apply(root, {"action": "pause", "id": sid}, "0" * 64, now=FIXED_NOW)
            alias_res = vault_api.context_owner_apply(root, {"action": "pause", "id": sid}, rev_now, now=FIXED_NOW)
            self.assertEqual(alias_res["status"], "paused")
            self.assertNotEqual(alias_res["revision"], rev_now)

    def test_ancestor_scope_break_no_silent_reenable_and_return_approved_drift(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, bid_task = self._seed_pair(root, fx["targets"]["T"], title="Предок", body="Текст")
            bid_trip = self._apply(root, {"action": "save_binding", "binding": _binding_payload(sid, fx["targets"]["Trip"])})["affected"][0]["id"]
            bid_q = self._apply(root, {"action": "save_binding", "binding": _binding_payload(sid, fx["targets"]["Q"], group="g-q")})["affected"][0]["id"]

            # c) Archive ancestor project P -> descendant binding on task T marked brokenScope=True
            p_rev = vault_api.Workspace(root).get_record(fx["ids"]["P"])["revision"]
            vault_api.archive_record(root, fx["ids"]["P"], p_rev, force=True)
            d_t = vault_api.context_owner_detail(root, bid_task, now=FIXED_NOW)
            self.assertEqual((d_t["status"], d_t["brokenScope"]), ("needs_review", True))

            # Delete ancestor direction Home -> descendant binding on project Trip marked brokenScope=True,
            # and recreating Home on disk does NOT silently re-enable bid_trip
            home_path = storage.find_record(root, fx["ids"]["Home"])
            home_raw = home_path.read_bytes()
            home_rev = vault_api.Workspace(root).get_record(fx["ids"]["Home"])["revision"]
            vault_api.delete_record(root, fx["ids"]["Home"], home_rev, force=True)
            d_trip = vault_api.context_owner_detail(root, bid_trip, now=FIXED_NOW)
            self.assertEqual((d_trip["status"], d_trip["brokenScope"]), ("needs_review", True))

            home_path.write_bytes(home_raw)
            d_trip_recreated = vault_api.context_owner_detail(root, bid_trip, now=FIXED_NOW)
            self.assertEqual((d_trip_recreated["status"], d_trip_recreated["brokenScope"]), ("needs_review", True))
            self._apply(root, {"action": "reconcile", "id": bid_trip, "mode": "confirm_scope"})
            self.assertEqual(vault_api.context_owner_detail(root, bid_trip, now=FIXED_NOW)["status"], "active")

            # e) reconcile(mode="return_approved") preserves needs_review in immediate response when scope drift exists
            bind_q_md = root / f"Settings/Workflows/Context/Bindings/{bid_q}.md"
            approved_bytes = bind_q_md.read_bytes()
            bind_q_md.write_bytes(approved_bytes.replace(b"order: 100", b"order: 200").replace(b'"order": 100', b'"order": 200'))
            q_rec = storage.read_record(storage.find_record(root, fx["ids"]["Q"]))
            storage.edit(root, fx["ids"]["Q"], q_rec["revision"], {"direction": fx["ids"]["Home"]})

            ret = self._apply(root, {"action": "reconcile", "id": bid_q, "mode": "return_approved"})
            self.assertEqual(ret["status"], "needs_review")
            self.assertEqual(bind_q_md.read_bytes(), approved_bytes)
            self.assertEqual(vault_api.context_owner_detail(root, bid_q, now=FIXED_NOW)["status"], "needs_review")
            self._apply(root, {"action": "reconcile", "id": bid_q, "mode": "confirm_scope"})
            self.assertEqual(vault_api.context_owner_detail(root, bid_q, now=FIXED_NOW)["status"], "active")

    def test_forget_accepted_proposal_canary_and_save_binding_cs07(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            s_keep = self._apply(root, {"action": "save_skill", "skill": {"title": "Базовый", "body": "Базовое тело"}})["affected"][0]["id"]
            c_pair, c_bind = "CS07_PAIR_CANARY_9182", "CS07_BIND_CANARY_9183"
            cases = (
                ("context_skill", {"action": "save_pair", "skill": {"title": f"Навык {c_pair}", "body": f"Тело {c_pair}."},
                 "binding": {"target": fx["targets"]["P"], "coverage": "self", "operations": ["analyze"], "match": "when", "condition": f"Усл {c_pair}"}}),
                ("context_binding", {"action": "save_binding", "binding": _binding_payload(s_keep, fx["targets"]["Q"], condition=f"Усл {c_bind}")}),
            )
            for kind, chg in cases:
                pid, req_id = self._seed_proposal(root, chg)
                acc = self._apply(root, {"action": "accept", "id": pid})
                rec_id = next(r["id"] for r in acc["affected"] if r["kind"] == kind)
                rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
                prev = vault_api.context_owner_preview(root, {"action": "forget", "id": rec_id}, rev, now=FIXED_NOW)
                self.assertEqual(prev["before"]["forgetPlan"]["proposalsCount"], 1)
                self.assertIn(pid, prev["before"]["forgetPlan"]["ids"])
                self._apply(root, {"action": "forget", "id": rec_id})
                self.assertFalse((root / f"Settings/Workflows/Context/Proposals/{pid}.md").exists())
                self.assertFalse((root / f"Settings/State/preferences/context/{pid}.json").exists())
                self.assertEqual(vault_api.context_receipt(root, {"audience": "owner", "requestId": req_id}), {"status": "gone"})
            self.assertEqual(vault_api.context_owner_detail(root, s_keep, now=FIXED_NOW)["status"], "active")
            for p in (root / "Settings").rglob("*"):
                if p.is_file():
                    raw = p.read_text(encoding="utf-8", errors="ignore")
                    self.assertNotIn(c_pair, raw)
                    self.assertNotIn(c_bind, raw)

    def test_reconcile_accept_edit_and_restore_preserve_scope_cs27(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, bid = self._seed_pair(root, fx["targets"]["P"], title="Смена родителя", body="Текст")
            self._apply(root, {"action": "save_binding", "binding": {"id": bid, **_binding_payload(sid, fx["targets"]["P"], condition="Когда v2")}})
            fp_it = vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["scopeFingerprint"]

            p_rec = storage.read_record(storage.find_record(root, fx["ids"]["P"]))
            storage.edit(root, fx["ids"]["P"], p_rec["revision"], {"direction": fx["ids"]["Home"]})
            bind_md = root / f"Settings/Workflows/Context/Bindings/{bid}.md"
            bind_md.write_bytes(bind_md.read_bytes().replace(b"order: 100", b"order: 120"))
            q_p = {"target": fx["targets"]["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}

            for action_payload, exp_ver in (({"action": "reconcile", "id": bid, "mode": "accept_edit"}, 3), ({"action": "restore", "id": bid, "version": 1}, 4)):
                rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
                self.assertTrue(vault_api.context_owner_preview(root, action_payload, rev, now=FIXED_NOW)["warnings"])
                self._apply(root, action_payload)
                d_row = vault_api.context_owner_detail(root, bid, now=FIXED_NOW)
                self.assertEqual((d_row["status"], d_row["version"], d_row["scopeFingerprint"]), ("needs_review", exp_ver, fp_it))
                self.assertEqual(vault_api.context_candidates(root, q_p, now=FIXED_NOW)["status"], "needs_review")

            self._apply(root, {"action": "reconcile", "id": bid, "mode": "confirm_scope"})
            d_ok = vault_api.context_owner_detail(root, bid, now=FIXED_NOW)
            self.assertEqual((d_ok["status"], d_ok["version"]), ("active", 4))
            self.assertNotEqual(d_ok["scopeFingerprint"], fp_it)
            self.assertEqual(vault_api.context_candidates(root, q_p, now=FIXED_NOW)["status"], "ok")

            # brokenScope=True is preserved across restore until confirm_scope
            p_path = storage.find_record(root, fx["ids"]["P"])
            p_raw = p_path.read_bytes()
            vault_api.delete_record(root, fx["ids"]["P"], vault_api.Workspace(root).get_record(fx["ids"]["P"])["revision"], force=True)
            self._apply(root, {"action": "restore", "id": bid, "version": 1})
            d_brk = vault_api.context_owner_detail(root, bid, now=FIXED_NOW)
            self.assertEqual((d_brk["status"], d_brk["brokenScope"]), ("needs_review", True))
            p_path.write_bytes(p_raw)
            self._apply(root, {"action": "reconcile", "id": bid, "mode": "confirm_scope"})
            d_fixed = vault_api.context_owner_detail(root, bid, now=FIXED_NOW)
            self.assertEqual((d_fixed["status"], d_fixed["brokenScope"]), ("active", False))

    def test_scope_broken_channel_and_fork_expired_cs41_cs43(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, bid_q = self._seed_pair(root, fx["targets"]["Q"], title="Каналы", body="Текст")
            bid_p = self._apply(root, {"action": "save_binding", "binding": _binding_payload(sid, fx["targets"]["P"])})["affected"][0]["id"]
            bid_per = self._apply(root, {"action": "save_binding", "binding": _binding_payload(sid, fx["targets"]["person_namesake"])})["affected"][0]["id"]
            bid_t = self._apply(root, {"action": "save_binding", "binding": _binding_payload(sid, fx["targets"]["Trip"])})["affected"][0]["id"]

            q_rev = vault_api.Workspace(root).get_record(fx["ids"]["Q"])["revision"]
            self.assertEqual(run_cli(root, "record-archive", fx["ids"]["Q"], "--revision", q_rev, "--apply", "--force", json_flag=True).returncode, 0)
            p_rev = vault_api.Workspace(root).get_record(fx["ids"]["P"])["revision"]
            self.assertEqual(run_cli(root, "record-delete", fx["ids"]["P"], "--revision", p_rev, "--apply", "--force", json_flag=True).returncode, 0)
            keep_rev = people_api.resolve_context_target(root, "person", fx["ids"]["person_a"])["revision"]
            merge_rev = people_api.resolve_context_target(root, "person", fx["ids"]["person_namesake"])["revision"]
            self.assertEqual(run_cli(root, "person-merge", fx["ids"]["person_a"], fx["ids"]["person_namesake"], "--keep-revision", keep_rev, "--merge-revision", merge_rev, "--apply", json_flag=True).returncode, 0)
            for bid_cli in (bid_q, bid_p, bid_per):
                ev = vault_api.context_owner_detail(root, bid_cli, now=FIXED_NOW)["events"][-1]
                self.assertEqual((ev["action"], ev["channel"]), ("scope_broken", "cli"))

            t_rev = vault_api.Workspace(root).get_record(fx["ids"]["Trip"])["revision"]
            vault_api.archive_record(root, fx["ids"]["Trip"], t_rev, force=True, channel="owner_web")
            ev_web = vault_api.context_owner_detail(root, bid_t, now=FIXED_NOW)["events"][-1]
            self.assertEqual((ev_web["action"], ev_web["channel"]), ("scope_broken", "owner_web"))

            _, exp_bid = self._seed_pair(root, fx["targets"]["Home"], title="Срочный форк", valid_until="2026-05-11T00:00:00Z")
            later = "2026-05-12T00:00:00Z"
            with patch("second_brain.personalization.context_model.datetime", _fixed_clock(later)):
                skills_before = len(list((root / "Settings/Workflows/Context/Skills").glob("*.md")))
                with self.assertRaisesRegex(ValueError, "invalid_fields"):
                    self._apply(root, {"action": "fork", "id": exp_bid, "skill": {"title": "Копия", "body": "Новое тело"}}, now=later)
                self.assertEqual(len(list((root / "Settings/Workflows/Context/Skills").glob("*.md"))), skills_before)


if __name__ == "__main__":
    unittest.main()
