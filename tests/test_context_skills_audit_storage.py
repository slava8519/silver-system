"""Audit remediation storage-core regression tests (D01-D03, D11-D12, Wave 0, Exceptions #1-#2)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Mapping
import unittest
from unittest.mock import patch
import uuid

from second_brain.core import storage
from second_brain.personalization import api as p_api
from second_brain.personalization import context_schemas
from second_brain.vault import api as vault_api

if __package__:
    from .context_skills_fixture import FIXED_NOW, build_context_skills_vault
else:
    from context_skills_fixture import FIXED_NOW, build_context_skills_vault


def _fixed_clock(moment_utc: str) -> type[datetime]:
    moment = datetime.strptime(moment_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> _Clock:
            dt = moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)
            return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)

    return _Clock


def _apply(root: Path, payload: Mapping[str, Any], *, now: str = FIXED_NOW) -> dict[str, Any]:
    rev = vault_api.context_owner_view(root, now=now)["revision"]
    return vault_api.context_owner_apply(root, dict(payload), rev, now=now)


def _seed_pair(
    root: Path,
    target: Mapping[str, Any],
    *,
    title: str = "Методика",
    body: str = "Шаг 1.",
    valid_until: str | None = None,
    now: str = FIXED_NOW,
) -> tuple[str, str]:
    bd: dict[str, Any] = {
        "target": dict(target),
        "coverage": "self",
        "operations": ["analyze"],
        "purpose": "owner",
        "match": "always",
        "order": 100,
    }
    if valid_until is not None:
        bd["validUntil"] = valid_until
    res = _apply(root, {"action": "save_pair", "skill": {"title": title, "body": body}, "binding": bd}, now=now)
    affected = {r["kind"]: r["id"] for r in res["affected"]}
    return str(affected["context_skill"]), str(affected["context_binding"])


def _seed_proposal(
    root: Path,
    change: Mapping[str, Any],
    *,
    now: str = FIXED_NOW,
    request_id: str | None = None,
) -> tuple[str, str, dict[str, Any]]:
    with storage.write_lock(root):
        book = p_api.load_context_book(root, now=now)
        prev = p_api.context_preview_proposal(
            book, change=change, scope_resolver=lambda tgt: vault_api.context_target_chain(root, tgt),
        )
        req_id = request_id or str(uuid.uuid4())
        out = p_api.context_propose_change(
            book,
            change=change,
            revision=prev["revision"],
            request_id=req_id,
            scope_resolver=lambda tgt: vault_api.context_target_chain(root, tgt),
        )
        book.publish()
    return str(out["proposalId"]), req_id, dict(out)


class ContextSkillsAuditStorageTests(unittest.TestCase):
    def test_proposal_referenced_ids_schema_and_persistence(self) -> None:
        uid1, uid2 = str(uuid.uuid4()), str(uuid.uuid4())
        base_item: dict[str, Any] = {
            "schema_version": 1,
            "kind": "context_proposal",
            "id": uid1,
            "status": "proposed",
            "createdAt": FIXED_NOW,
            "origin": "agent_proposal",
            "digest": "a" * 64,
            "events": [{"action": "propose", "at": FIXED_NOW, "channel": "cli"}],
            "evidenceFingerprint": "b" * 64,
        }
        context_schemas.validate_state_item({**base_item, "referencedIds": []}, uid1)
        context_schemas.validate_state_item({**base_item, "referencedIds": [uid1, uid2]}, uid1)
        for bad_refs in ("not-a-list", {}, [123], [uid1.upper()], ["not-uuid"], [uid1, uid1]):
            with self.subTest(bad_refs=bad_refs), self.assertRaisesRegex(ValueError, "damaged"):
                context_schemas.validate_state_item({**base_item, "referencedIds": bad_refs}, uid1)

        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, bid = _seed_pair(root, fx["targets"]["P"])
            s_rev = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["revision"]
            b_rev = vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["revision"]

            pid_pair, _, _ = _seed_proposal(root, {
                "action": "save_pair",
                "skill": {"title": "Новая", "body": "Тело"},
                "binding": {"target": fx["targets"]["P"], "operations": ["analyze"], "match": "always"},
            })
            pid_sk, _, _ = _seed_proposal(root, {
                "action": "save_skill",
                "skill": {"id": sid, "revision": s_rev, "title": "Правка", "body": "Новое тело"},
            })
            pid_bd, _, _ = _seed_proposal(root, {
                "action": "save_binding",
                "binding": {
                    "id": bid, "revision": b_rev, "skillId": sid, "target": fx["targets"]["P"],
                    "operations": ["analyze"], "match": "always", "order": 55,
                },
            })
            book = p_api.load_context_book(root, now=FIXED_NOW)
            self.assertEqual(book.items[pid_pair]["referencedIds"], [])
            self.assertEqual(book.items[pid_sk]["referencedIds"], [sid])
            self.assertEqual(book.items[pid_bd]["referencedIds"], sorted([bid, sid]))

    def test_d01_revoked_and_changed_cards_never_poison_approved_snapshot_or_forget(self) -> None:
        for mode in ("changedOnly", "revoked"):
            for delete_target in ("A", "B"):
                with (
                    self.subTest(mode=mode, delete=delete_target),
                    TemporaryDirectory() as tmp,
                    patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)),
                ):
                    fx = build_context_skills_vault(Path(tmp) / "vault")
                    root = fx["root"]
                    sa, ba = _seed_pair(root, fx["targets"]["Home"], title="A", body="Body A")
                    sb, _ = _seed_pair(root, fx["targets"]["IT"], title="B", body="Body B")

                    bind_md = root / f"Settings/Workflows/Context/Bindings/{ba}.md"
                    bind_md.write_text(bind_md.read_text(encoding="utf-8").replace(sa, sb), encoding="utf-8")
                    if mode == "revoked":
                        _apply(root, {"action": "revoke", "id": ba})

                    book = p_api.load_context_book(root, now=FIXED_NOW)
                    self.assertNotIn(ba, book.cards)
                    self.assertIn(ba, book.inspected)
                    snap = p_api.approved_snapshot_card(book, book.items[ba])
                    self.assertIsNotNone(snap)
                    self.assertEqual(snap["skillId"], sa)  # type: ignore[index]

                    view_b = p_api.context_owner_view_data(book)
                    by_id = {row["id"]: row for row in view_b["items"]}
                    self.assertEqual(by_id[sa]["bindingCount"], 1)
                    self.assertEqual(by_id[sb]["bindingCount"], 1)
                    self.assertEqual(by_id[ba]["skillId"], sa)

                    target_sid = sa if delete_target == "A" else sb
                    res = _apply(root, {"action": "forget", "id": target_sid})
                    if delete_target == "B":
                        self.assertNotIn(ba, res["forgotten"])
                        self.assertTrue(bind_md.is_file())
                    else:
                        self.assertIn(ba, res["forgotten"])
                        self.assertFalse(bind_md.exists())
                        self.assertFalse((root / f"Settings/Workflows/Context/Versions/{ba}").exists())
                    chk = vault_api.context_check(root)
                    if mode == "revoked" or delete_target == "A":
                        self.assertEqual(chk["status"], "ok", chk)
                    else:
                        self.assertEqual(chk["counts"]["byCode"], {"context.changed_card": 1})

    def test_d01_sibling_bypasses_fork_reconcile_and_scope_break(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sa, ba = _seed_pair(root, fx["targets"]["P"], title="Skill A", body="Body A")
            bind_md = root / f"Settings/Workflows/Context/Bindings/{ba}.md"
            bind_md.write_text(
                bind_md.read_text(encoding="utf-8").replace(fx["ids"]["P"], fx["ids"]["Q"]),
                encoding="utf-8",
            )
            # prepare_scope_break_changes must use approved target (P), not unapproved working edit (Q)
            self.assertEqual(
                p_api.prepare_scope_break_changes(
                    root, [fx["ids"]["Q"]], now=FIXED_NOW,
                    scope_resolver=lambda t: vault_api.context_target_chain(root, t),
                ),
                [],
            )
            updates = p_api.prepare_scope_break_changes(
                root, [fx["ids"]["P"]], now=FIXED_NOW,
                scope_resolver=lambda t: vault_api.context_target_chain(root, t),
            )
            self.assertTrue(any(p.name == f"{ba}.json" for p, _, _ in updates))

            # Corrupt Versions/<ba>/1.md -> fork_binding and _reconcile_accept_edit fail closed with damaged
            ver_ba = root / f"Settings/Workflows/Context/Versions/{ba}/1.md"
            orig_ver = ver_ba.read_bytes()
            ver_ba.write_bytes(b"corrupt")
            with storage.write_lock(root):
                book = p_api.load_context_book(root, now=FIXED_NOW)
                with self.assertRaisesRegex(ValueError, "damaged"):
                    p_api.context_apply_owner_action(
                        book, {"action": "reconcile", "id": ba, "mode": "accept_edit"},
                        scope_fingerprint=book.items[ba]["scopeFingerprint"],
                    )
            ver_ba.write_bytes(orig_ver)
            _apply(root, {"action": "reconcile", "id": ba, "mode": "return_approved"})
            with storage.write_lock(root):
                book2 = p_api.load_context_book(root, now=FIXED_NOW)
                book2.raw[ver_ba] = b"corrupt"
                with self.assertRaisesRegex(ValueError, "damaged"):
                    p_api.context_apply_owner_action(
                        book2, {"action": "fork", "id": ba, "skill": {"title": "New", "body": "Body"}},
                    )
            self.assertEqual(vault_api.context_check(root)["status"], "ok")
            _ = sa

    def test_d02_forget_uses_referenced_ids_and_legacy_fail_closed(self) -> None:
        for mode in ("intact", "malformed", "changedTarget"):
            with (
                self.subTest(mode=mode),
                TemporaryDirectory() as tmp,
                patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)),
            ):
                fx = build_context_skills_vault(Path(tmp) / "vault")
                root = fx["root"]
                sa, _ = _seed_pair(root, fx["targets"]["P"], title="SA", body="Body A")
                sb, _ = _seed_pair(root, fx["targets"]["Perf"], title="SB", body="Body B")
                s_rev = vault_api.context_owner_detail(root, sa, now=FIXED_NOW)["revision"]
                pid, req_id, _ = _seed_proposal(root, {
                    "action": "save_skill",
                    "skill": {"id": sa, "revision": s_rev, "title": "Ed", "body": "CANARY-PROPOSAL"},
                })
                prop_md = root / f"Settings/Workflows/Context/Proposals/{pid}.md"
                if mode == "malformed":
                    prop_md.write_text(prop_md.read_text(encoding="utf-8").replace("change: {", "change: {,"), encoding="utf-8")
                elif mode == "changedTarget":
                    prop_md.write_text(prop_md.read_text(encoding="utf-8").replace(sa, sb), encoding="utf-8")
                _apply(root, {"action": "reject", "id": pid})

                book = p_api.load_context_book(root, now=FIXED_NOW)
                self.assertTrue(p_api.proposal_references_any(book, pid, {sa}))
                self.assertFalse(p_api.proposal_references_any(book, pid, {sb}))
                plan = p_api.plan_forget(book, sa)
                self.assertIn(pid, plan["deleteIds"])
                self.assertEqual(plan["proposalsCount"], 1)

                _apply(root, {"action": "forget", "id": sa})
                self.assertFalse(prop_md.exists())
                self.assertFalse((root / f"Settings/State/preferences/context/{pid}.json").exists())
                self.assertEqual(vault_api.context_receipt(root, {"audience": "owner", "requestId": req_id}), {"status": "gone"})
                self.assertEqual(vault_api.context_check(root)["status"], "ok")

        # Legacy proposal lacking referencedIds: intact works, tampered fails closed
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sa, _ = _seed_pair(root, fx["targets"]["P"], title="SA", body="Body A")
            s_rev = vault_api.context_owner_detail(root, sa, now=FIXED_NOW)["revision"]
            pid, _, _ = _seed_proposal(root, {
                "action": "save_skill",
                "skill": {"id": sa, "revision": s_rev, "title": "Ed", "body": "Legacy"},
            })
            st_path = root / f"Settings/State/preferences/context/{pid}.json"
            ctrl_path = root / "Settings/State/preferences/context/control.json"
            st_obj = json.loads(st_path.read_text(encoding="utf-8"))
            st_obj.pop("referencedIds", None)
            st_bytes = context_schemas.serialize_context_json(st_obj)
            st_path.write_bytes(st_bytes)
            ctrl_obj = json.loads(ctrl_path.read_text(encoding="utf-8"))
            ctrl_obj["members"][pid] = p_api.context_digest(st_bytes)
            ctrl_obj["seal"] = p_api.context_digest({k: v for k, v in ctrl_obj.items() if k != "seal"})
            ctrl_path.write_bytes(context_schemas.serialize_context_json(ctrl_obj))

            book_ok = p_api.load_context_book(root, now=FIXED_NOW)
            self.assertTrue(p_api.proposal_references_any(book_ok, pid, {sa}))

            prop_md = root / f"Settings/Workflows/Context/Proposals/{pid}.md"
            prop_md.write_text(prop_md.read_text(encoding="utf-8").replace("Legacy", "Tampered"), encoding="utf-8")
            book_bad = p_api.load_context_book(root, now=FIXED_NOW)
            with self.assertRaisesRegex(ValueError, "damaged"):
                p_api.proposal_references_any(book_bad, pid, {sa})

    def test_d03_plan_forget_exact_counts_broken_scope_and_fail_closed(self) -> None:
        for extra_updates in (1, 3, 5):
            with (
                self.subTest(versions=extra_updates + 1),
                TemporaryDirectory() as tmp,
                patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)),
            ):
                fx = build_context_skills_vault(Path(tmp) / "vault")
                root = fx["root"]
                sid, bid = _seed_pair(root, fx["targets"]["Perf"], title="Orig", body="Body")
                for idx in range(extra_updates):
                    _apply(root, {
                        "action": "save_binding",
                        "binding": {
                            "id": bid, "skillId": sid, "target": fx["targets"]["Perf"],
                            "operations": ["analyze"], "match": "always", "order": 10 + idx,
                        },
                    })
                _apply(root, {"action": "fork", "id": bid, "skill": {"title": "Forked", "body": "Fork body"}})

                book = p_api.load_context_book(root, now=FIXED_NOW)
                plan = p_api.plan_forget(book, sid)
                expected_anon_vers = list(range(1, extra_updates + 2))
                self.assertEqual(plan["deleteIds"], [sid])
                self.assertEqual(plan["deletedSnapshots"], [{"id": sid, "kind": "context_skill", "versions": [1]}])
                self.assertEqual(plan["anonymizedSnapshots"], [{
                    "id": bid,
                    "kind": "context_binding",
                    "target": fx["targets"]["Perf"],
                    "currentVersion": extra_updates + 2,
                    "versions": expected_anon_vers,
                }])
                self.assertEqual(plan["anonymizedBindings"], [bid])
                self.assertEqual(plan["anonymizedBindingsCount"], 1)
                self.assertEqual(plan["bindingsCount"], 0)
                self.assertEqual(plan["proposalsCount"], 0)
                self.assertEqual(plan["versionsCount"], 1 + len(expected_anon_vers))

                _apply(root, {"action": "forget", "id": sid})
                remaining = sorted(int(f.stem) for f in (root / f"Settings/Workflows/Context/Versions/{bid}").glob("*.md"))
                self.assertEqual(remaining, [extra_updates + 2])
                self.assertEqual(vault_api.context_check(root)["status"], "ok")

        # brokenScope bindings ARE included in forget(skill); corrupt snapshot fails closed without mutating
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, bid = _seed_pair(root, fx["targets"]["P"], title="Scope", body="Body")
            p_rev = vault_api.Workspace(root).get_record(fx["ids"]["P"])["revision"]
            vault_api.delete_record(root, fx["ids"]["P"], p_rev, force=True)
            self.assertTrue(vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["brokenScope"])

            ver_snap = root / f"Settings/Workflows/Context/Versions/{bid}/1.md"
            orig_snap = ver_snap.read_bytes()
            ver_snap.write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "damaged"):
                _apply(root, {"action": "forget", "id": sid})
            self.assertTrue((root / f"Settings/Workflows/Context/Skills/{sid}.md").is_file())
            ver_snap.write_bytes(orig_snap)

            res = _apply(root, {"action": "forget", "id": sid})
            self.assertEqual(set(res["forgotten"]), {sid, bid})
            self.assertEqual(vault_api.context_check(root)["status"], "ok")

    def test_d11_expired_proposal_replay_preserves_receipt_and_gone_semantics(self) -> None:
        t0, exp_t, t_after = "2026-12-24T00:00:00Z", "2026-12-25T00:00:00Z", "2026-12-26T00:00:00Z"
        for do_forget in (False, True):
            with (
                self.subTest(forget=do_forget),
                TemporaryDirectory() as tmp,
                patch("second_brain.personalization.context_model.datetime", _fixed_clock(t0)),
            ):
                fx = build_context_skills_vault(Path(tmp) / "vault")
                root = fx["root"]
                chg = {
                    "action": "save_pair",
                    "skill": {"title": "Срочный", "body": "Текст"},
                    "binding": {"target": fx["targets"]["P"], "operations": ["analyze"], "match": "always", "validUntil": exp_t},
                }
                prev = vault_api.context_preview(root, {"audience": "owner", "change": chg}, now=t0)
                req_id = str(uuid.uuid4())
                req = {"audience": "owner", "change": chg, "revision": prev["revision"], "requestId": req_id}
                prop = vault_api.context_propose(root, req, now=t0)
                if do_forget:
                    _apply(root, {"action": "forget", "id": prop["proposalId"]}, now=t0)

                with patch("second_brain.personalization.context_model.datetime", _fixed_clock(t_after)):
                    replayed = vault_api.context_propose(root, req, now=t_after)
                    if do_forget:
                        self.assertEqual(replayed, {"status": "gone"})
                    else:
                        self.assertEqual(replayed, prop)
                        conflict_req = {**req, "change": {**chg, "skill": {"title": "Иной", "body": "Другой"}}}
                        with self.assertRaisesRegex(ValueError, "conflict"):
                            vault_api.context_propose(root, conflict_req, now=t_after)

                    with self.assertRaisesRegex(ValueError, "invalid_fields"):
                        vault_api.context_propose(root, {**req, "requestId": str(uuid.uuid4())}, now=t_after)

    def test_d12_idempotent_save_and_changed_flag_across_actions(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, bid = _seed_pair(root, fx["targets"]["P"], title="Идемпотентный", body="Исходный текст.")
            sk_detail_before = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)
            bd_detail_before = vault_api.context_owner_detail(root, bid, now=FIXED_NOW)
            gen_before = json.loads((root / "Settings/State/preferences/context/control.json").read_text(encoding="utf-8"))["generation"]

            sk_again = _apply(root, {"action": "save_skill", "skill": {"id": sid, "title": "Идемпотентный", "body": "Исходный текст."}})
            self.assertFalse(sk_again["changed"])
            self.assertEqual(sk_again["affected"][0]["version"], 1)
            self.assertEqual(vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["events"], sk_detail_before["events"])
            self.assertEqual(vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["revision"], sk_detail_before["revision"])

            bd_again = _apply(root, {
                "action": "save_binding",
                "binding": {"id": bid, "skillId": sid, "target": fx["targets"]["P"], "operations": ["analyze"], "match": "always"},
            })
            self.assertFalse(bd_again["changed"])
            self.assertEqual(bd_again["affected"][0]["version"], 1)
            self.assertEqual(vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["events"], bd_detail_before["events"])
            self.assertEqual(vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["revision"], bd_detail_before["revision"])
            gen_after = json.loads((root / "Settings/State/preferences/context/control.json").read_text(encoding="utf-8"))["generation"]
            self.assertEqual(gen_after, gen_before)

            # Idempotent accept_proposal marks proposal accepted without incrementing target version
            s_rev = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["revision"]
            pid_noop, _, _ = _seed_proposal(root, {
                "action": "save_skill",
                "skill": {"id": sid, "revision": s_rev, "title": "Идемпотентный", "body": "Исходный текст."},
            })
            acc_noop = _apply(root, {"action": "accept", "id": pid_noop})
            self.assertTrue(acc_noop["changed"])
            self.assertEqual(acc_noop["affected"][0]["version"], 1)
            self.assertEqual(vault_api.context_owner_detail(root, pid_noop, now=FIXED_NOW)["status"], "accepted")

            # Explicit restore creates v2 with changed=True
            restored = _apply(root, {"action": "restore", "id": sid, "version": 1})
            self.assertTrue(restored["changed"])
            self.assertEqual(restored["affected"][0]["version"], 2)

    def test_exceptions_1_and_2_dedup_evidence_and_reconcile_schema_version(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]

            # Exception #1: editing project P changes evidenceFingerprint -> no stale dedup
            pair_chg = {
                "action": "save_pair",
                "skill": {"title": "Для P", "body": "Текст"},
                "binding": {"target": fx["targets"]["P"], "operations": ["analyze"], "match": "always"},
            }
            pid1, _, _ = _seed_proposal(root, pair_chg)
            p_path = storage.find_record(root, fx["ids"]["P"])
            p_path.write_text(p_path.read_text(encoding="utf-8") + "\nИзменение.\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "stale_revision"):
                _apply(root, {"action": "accept", "id": pid1})
            pid2, _, _ = _seed_proposal(root, pair_chg)
            self.assertNotEqual(pid1, pid2)
            acc = _apply(root, {"action": "accept", "id": pid2})
            self.assertEqual(acc["status"], "accepted")

            # Exception #1: proposal in book.review is never deduplicated
            sk_chg = {"action": "save_skill", "skill": {"title": "Ревью", "body": "Тело"}}
            pid_r1, _, _ = _seed_proposal(root, sk_chg)
            prop_md = root / f"Settings/Workflows/Context/Proposals/{pid_r1}.md"
            prop_md.write_text(prop_md.read_text(encoding="utf-8").replace("Тело", "Правка"), encoding="utf-8")
            pid_r2, _, _ = _seed_proposal(root, sk_chg)
            self.assertNotEqual(pid_r1, pid_r2)

            # Exception #2: reconcile(accept_edit) rejects non-int schema_version, repairs version: false
            sid = next(r["id"] for r in acc["affected"] if r["kind"] == "context_skill")
            sk_md = root / f"Settings/Workflows/Context/Skills/{sid}.md"
            orig_sk = sk_md.read_text(encoding="utf-8")
            for bad_sv in ("schema_version: false", 'schema_version: "1"'):
                sk_md.write_text(orig_sk.replace("schema_version: 1", bad_sv), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "invalid_fields"):
                    _apply(root, {"action": "reconcile", "id": sid, "mode": "accept_edit"})
            sk_md.write_text(orig_sk.replace("schema_version: 1", "schema_version: 2"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "incompatible"):
                _apply(root, {"action": "reconcile", "id": sid, "mode": "accept_edit"})

            sk_md.write_text(orig_sk.replace("\nversion: 1\n", "\nversion: false\n"), encoding="utf-8")
            rec_ok = _apply(root, {"action": "reconcile", "id": sid, "mode": "accept_edit"})
            self.assertTrue(rec_ok["changed"])
            self.assertEqual(vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["version"], 2)


if __name__ == "__main__":
    unittest.main()
