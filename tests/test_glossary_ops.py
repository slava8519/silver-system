"""Operational tests for Glossary v2: 3-direction lookup, proposals, owner mutations, brokenScope, and perf."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
import uuid

from second_brain.core import storage
from second_brain.vault import api as vault_api

if __package__:
    from .glossary_fixture import FIXED_NOW, build_glossary_vault, seed_200_terms, seed_glossary_samples
else:
    from glossary_fixture import FIXED_NOW, build_glossary_vault, seed_200_terms, seed_glossary_samples


class GlossaryOpsTests(unittest.TestCase):
    def test_3_direction_batch_lookup_homonym_precedence_and_proposed_guard(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            seed_glossary_samples(root, ids)

            # Project P overrides IT direction for "ТТ", vault resolves "РГ", "Канарейка" returns status="proposed"
            res = vault_api.glossary_lookup(root, {
                "terms": ["РГ", "ТТ", "Канареечный выкат", "НеизвестноеСлово"],
                "projectId": ids["P"],
            }, now=FIXED_NOW)
            self.assertEqual(res["status"], "ok")
            self.assertTrue(res["dataOnly"])
            self.assertEqual(res["unknown"], ["НеизвестноеСлово"])
            by_idx = {m["index"]: m for m in res["matches"]}
            self.assertEqual((by_idx[0]["term"], by_idx[0]["matchedBy"], by_idx[0]["scope"]), ("Release Gate", "alias", "vault"))
            self.assertEqual((by_idx[1]["term"], by_idx[1]["scope"], by_idx[1]["definition"]), ("ТТ", "project", "Стенд прогона мобильного релиза."))
            self.assertEqual((by_idx[2]["term"], by_idx[2]["status"], by_idx[2]["matchedBy"]), ("Канарейка", "proposed", "alias"))
            self.assertIn("процентный релиз", by_idx[2]["question"])

            # Project Q (same IT direction, no project-level ТТ) falls back to IT direction "ТТ"
            res_q = vault_api.glossary_lookup(root, {"terms": ["тайм трекер"], "projectId": ids["Q"]}, now=FIXED_NOW)
            self.assertEqual(res_q["matches"][0]["scope"], "direction")
            self.assertEqual(res_q["matches"][0]["scopeId"], ids["IT"])

            # Home & Perf directions resolve independently
            res_h = vault_api.glossary_lookup(root, {"terms": ["ТТ"], "directionId": ids["Home"]}, now=FIXED_NOW)
            self.assertEqual(res_h["matches"][0]["definition"], "Домашний дневник пробежек и пульса.")
            res_p = vault_api.glossary_lookup(root, {"terms": ["изо е", "IES"], "directionId": ids["Perf"]}, now=FIXED_NOW)
            self.assertEqual(res_p["matches"][0]["outputForm"], "Iso E Super")
            self.assertEqual(res_p["matches"][1]["term"], "Изо Е Супер")

            # includeProposed=False hides proposed candidates
            res_no_prop = vault_api.glossary_lookup(root, {"terms": ["Канарейка"], "directionId": ids["IT"], "includeProposed": False}, now=FIXED_NOW)
            self.assertEqual(res_no_prop["matches"], [])
            self.assertEqual(res_no_prop["unknown"], ["Канарейка"])

            # Mismatched project/direction -> invalid_scope
            bad = vault_api.glossary_lookup(root, {"terms": ["ТТ"], "directionId": ids["Home"], "projectId": ids["P"]}, now=FIXED_NOW)
            self.assertEqual(bad["status"], "invalid_scope")

    def test_search_and_proposal_lifecycle_with_idempotency_and_merge_alias(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            seeded = seed_glossary_samples(root, ids)

            sr = vault_api.glossary_search(root, {"query": "Iso E", "scope": "direction", "scopeId": ids["Perf"], "status": "active"}, now=FIXED_NOW)
            self.assertEqual(sr["total"], 1)
            self.assertEqual(sr["items"][0]["outputForm"], "Iso E Super")

            # Propose add_alias on active Release Gate
            rg_id = seeded["release_gate"]
            req_id = str(uuid.uuid4())
            prev = vault_api.glossary_preview(root, {
                "audience": "owner",
                "change": {"action": "add_alias", "targetTermId": rg_id, "aliases": ["гейт выпуска"], "question": "Добавить как алиас?"},
            }, now=FIXED_NOW)
            self.assertEqual(prev["status"], "preview")
            prop1 = vault_api.glossary_propose(root, {"audience": "owner", "revision": prev["revision"], "requestId": req_id, "change": prev["change"]}, now=FIXED_NOW)
            self.assertEqual(prop1["status"], "proposed")
            self.assertFalse(prop1["deduplicated"])
            # Replay same requestId -> deduplicated=True
            prop2 = vault_api.glossary_propose(root, {"audience": "owner", "revision": prev["revision"], "requestId": req_id, "change": prev["change"]}, now=FIXED_NOW)
            self.assertTrue(prop2["deduplicated"])
            self.assertEqual(prop1["id"], prop2["id"])
            # Different payload on same requestId -> conflict
            with self.assertRaisesRegex(ValueError, "conflict"):
                vault_api.glossary_propose(root, {
                    "audience": "owner", "revision": prev["revision"], "requestId": req_id,
                    "change": {"action": "add_alias", "targetTermId": rg_id, "aliases": ["другой алиас"]},
                }, now=FIXED_NOW)

            self.assertEqual(vault_api.glossary_receipt(root, request_id=req_id, now=FIXED_NOW)["status"], "proposed")

            # Owner accepts add_alias proposal via owner_preview -> owner_apply
            view = vault_api.glossary_owner_view(root, now=FIXED_NOW)
            ap_prev = vault_api.glossary_owner_preview(root, {"action": "accept", "proposalId": prop1["id"]}, view["revision"], now=FIXED_NOW)
            self.assertTrue(ap_prev["valid"])
            ap_res = vault_api.glossary_owner_apply(root, {"action": "accept", "proposalId": prop1["id"]}, view["revision"], now=FIXED_NOW)
            self.assertIn("гейт выпуска", ap_res["item"]["aliases"])

            # Merge proposed term "Канарейка" as alias onto Release Gate, closing candidate
            rev2 = ap_res["revision"]
            merged = vault_api.glossary_owner_apply(root, {
                "action": "merge_alias", "targetTermId": rg_id, "aliases": ["Канарейка"], "sourceId": seeded["canary_proposed"],
            }, rev2, now=FIXED_NOW)
            self.assertIn("Канарейка", merged["item"]["aliases"])
            self.assertEqual(vault_api.glossary_owner_proposals(root, now=FIXED_NOW)["total"], 0)
            self.assertEqual(vault_api.glossary_owner_view(root, {"status": "archived"}, now=FIXED_NOW)["counts"]["archived"], 1)
            chk_merged = vault_api.glossary_check(root, now=FIXED_NOW)
            self.assertEqual(chk_merged["status"], "ok")
            self.assertEqual(chk_merged["issues"], [])

    def test_archive_proposed_term_merge_and_restore_digest_integrity(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            seeded = seed_glossary_samples(root, ids)
            prop_id = seeded["canary_proposed"]
            card_p = root / f"Settings/Glossary/{prop_id}.md"

            # 1. Archiving a proposed term directly keeps glossary_check clean (no false changed_card)
            rev = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            arch = vault_api.glossary_owner_apply(root, {"action": "archive", "id": prop_id}, rev, now=FIXED_NOW)
            self.assertEqual(arch["item"]["status"], "archived")
            chk = vault_api.glossary_check(root, now=FIXED_NOW)
            self.assertEqual(chk["status"], "ok")
            self.assertEqual(chk["issues"], [])

            # 2. Subsequent manual edit of the archived card triggers needs_review
            orig_bytes = card_p.read_bytes()
            card_p.write_bytes(orig_bytes.replace("Канарейка".encode("utf-8"), "Канарейка (правка)".encode("utf-8")))
            chk_edit = vault_api.glossary_check(root, now=FIXED_NOW)
            self.assertEqual(chk_edit["status"], "needs_review")
            self.assertIn("glossary.changed_card", {i["code"] for i in chk_edit["issues"]})

            # Reconcile restore_state on archived card restores bytes & stays clean
            rev_drift = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            vault_api.glossary_owner_apply(root, {"action": "reconcile", "id": prop_id, "mode": "restore_state"}, rev_drift, now=FIXED_NOW)
            self.assertEqual(card_p.read_bytes(), orig_bytes)
            self.assertEqual(vault_api.glossary_check(root, now=FIXED_NOW)["status"], "ok")

            # 3. GL-A06: Restoring a never-approved archived candidate (empty definition) returns status="proposed"
            # (previously this test asserted the pre-remediation bug where restore promoted it straight to "active").
            rev_ok = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            rest = vault_api.glossary_owner_apply(root, {"action": "restore", "id": prop_id}, rev_ok, now=FIXED_NOW)
            self.assertEqual(rest["item"]["status"], "proposed")
            self.assertIsNone(rest["item"]["approvedAt"])
            lu_prop = vault_api.glossary_lookup(root, {"terms": ["Канарейка"], "directionId": ids["IT"]}, now=FIXED_NOW)
            self.assertEqual(lu_prop["matches"][0]["status"], "proposed")
            with self.assertRaisesRegex(ValueError, "invalid_fields"):
                vault_api.glossary_owner_apply(root, {"action": "accept", "proposalId": prop_id}, rest["revision"], now=FIXED_NOW)
            accepted_c = vault_api.glossary_owner_apply(root, {
                "action": "accept", "proposalId": prop_id, "definition": "Поэтапный процентный релиз.",
            }, rest["revision"], now=FIXED_NOW)
            self.assertEqual(accepted_c["item"]["status"], "active")
            chk_restored = vault_api.glossary_check(root, now=FIXED_NOW)
            self.assertEqual(chk_restored["status"], "ok")
            self.assertEqual(chk_restored["issues"], [])

            # Editing restored active card via save and externally behaves cleanly
            saved = vault_api.glossary_owner_apply(root, {
                "action": "save", "id": prop_id, "term": "Канарейка", "aliases": ["Канареечный выкат"],
                "definition": "Поэтапный процентный релиз (обновл.).", "scope": "direction", "scopeId": ids["IT"],
            }, accepted_c["revision"], now=FIXED_NOW)
            self.assertEqual(saved["item"]["status"], "active")
            self.assertEqual(vault_api.glossary_check(root, now=FIXED_NOW)["status"], "ok")
            card_p.write_bytes(card_p.read_bytes() + b"\n<!-- drift -->\n")
            self.assertEqual(vault_api.glossary_check(root, now=FIXED_NOW)["status"], "needs_review")

            # Reconcile accept_card on active term then save keeps check clean (no stale reviewedDigest)
            valid_edit = saved["item"]["definition"].encode("utf-8")
            card_p.write_bytes(card_p.read_bytes().replace(valid_edit, b"External valid definition."))
            rev_active_drift = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            acc = vault_api.glossary_owner_apply(root, {"action": "reconcile", "id": prop_id, "mode": "accept_card"}, rev_active_drift, now=FIXED_NOW)
            self.assertEqual(vault_api.glossary_check(root, now=FIXED_NOW)["status"], "ok")
            vault_api.glossary_owner_apply(root, {
                "action": "save", "id": prop_id, "term": "Канарейка", "aliases": ["Канареечный выкат"],
                "definition": "Обновлено владельцем.", "scope": "direction", "scopeId": ids["IT"],
            }, acc["revision"], now=FIXED_NOW)
            chk_final = vault_api.glossary_check(root, now=FIXED_NOW)
            self.assertEqual(chk_final["status"], "ok")
            self.assertEqual(chk_final["issues"], [])

    def test_uniqueness_archive_restore_forget_and_broken_scope(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            seeded = seed_glossary_samples(root, ids)
            rg_id = seeded["release_gate"]
            rev = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]

            # Duplicate term / alias in same scope -> duplicate / alias_exists
            with self.assertRaisesRegex(ValueError, "duplicate"):
                vault_api.glossary_owner_apply(root, {"action": "save", "term": "release gate", "definition": "Дубль.", "scope": "vault"}, rev, now=FIXED_NOW)
            with self.assertRaisesRegex(ValueError, "alias_exists"):
                vault_api.glossary_owner_apply(root, {"action": "save", "term": "Новый", "aliases": ["РГ"], "definition": "Коллизия.", "scope": "vault"}, rev, now=FIXED_NOW)

            # Archive keeps card on disk, restore brings it back, forget deletes card & sets gone tombstone
            arch = vault_api.glossary_owner_apply(root, {"action": "archive", "id": rg_id}, rev, now=FIXED_NOW)
            self.assertTrue((root / f"Settings/Glossary/{rg_id}.md").exists())
            rest = vault_api.glossary_owner_apply(root, {"action": "restore", "id": rg_id}, arch["revision"], now=FIXED_NOW)
            self.assertEqual(rest["item"]["status"], "active")
            forg = vault_api.glossary_owner_apply(root, {"action": "forget", "id": seeded["canary_proposed"]}, rest["revision"], now=FIXED_NOW)
            self.assertFalse((root / f"Settings/Glossary/{seeded['canary_proposed']}.md").exists())
            self.assertEqual(vault_api.glossary_receipt(root, request_id="11111111-1111-4111-8111-111111111111", now=FIXED_NOW)["status"], "gone")

            # Archive direction IT -> marks IT and child project P glossary terms brokenScope=True
            it_rec = storage.read_record(storage.find_record(root, ids["IT"]))
            vault_api.archive_record(root, ids["IT"], it_rec["revision"], force=True)
            it_term = vault_api.glossary_search(root, {"status": "all", "scope": "direction", "scopeId": ids["IT"]}, now=FIXED_NOW)["items"][0]
            p_term = vault_api.glossary_search(root, {"status": "all", "scope": "project", "scopeId": ids["P"]}, now=FIXED_NOW)["items"][0]
            self.assertTrue(it_term["brokenScope"])
            self.assertTrue(p_term["brokenScope"])
            # Lookup excludes brokenScope terms
            self.assertEqual(vault_api.glossary_lookup(root, {"terms": ["тайм трекер"], "directionId": ids["IT"]}, now=FIXED_NOW)["status"], "invalid_scope")
            # Rebind broken term to Home fails with duplicate (Home already has "ТТ"); rebind to Perf succeeds
            rev_b = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            with self.assertRaisesRegex(ValueError, "duplicate"):
                vault_api.glossary_owner_apply(root, {
                    "action": "reconcile", "id": p_term["id"], "mode": "rebind_scope", "scope": "direction", "scopeId": ids["Home"],
                }, rev_b, now=FIXED_NOW)
            rebound = vault_api.glossary_owner_apply(root, {
                "action": "reconcile", "id": p_term["id"], "mode": "rebind_scope", "scope": "direction", "scopeId": ids["Perf"],
            }, rev_b, now=FIXED_NOW)
            self.assertFalse(rebound["item"]["brokenScope"])

    def test_200_terms_batch_lookup_under_50ms(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            active_aliases = seed_200_terms(root, ids)
            batch = active_aliases[:30]

            # Warm once, then measure 30-term batch lookup across 200 terms
            vault_api.glossary_lookup(root, {"terms": batch, "projectId": ids["P"]}, now=FIXED_NOW)
            t0 = time.perf_counter()
            res = vault_api.glossary_lookup(root, {"terms": batch, "projectId": ids["P"]}, now=FIXED_NOW)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(res["status"], "ok")
            self.assertGreaterEqual(len(res["matches"]), 10)
            self.assertLessEqual(elapsed_ms, 50.0, f"200_terms_30_lookup_ms={elapsed_ms:.3f}")

    def test_owner_view_includes_needs_review_in_lifecycle_tabs_and_when_disabled(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            seeded = seed_glossary_samples(root, ids)
            rg_id, prop_id, arch_id = seeded["release_gate"], seeded["canary_proposed"], seeded["tt_home"]

            rev = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            vault_api.glossary_owner_apply(root, {"action": "archive", "id": arch_id}, rev, now=FIXED_NOW)

            # Tamper cards externally across active, proposed, and archived lifecycle states
            for tid in (rg_id, prop_id, arch_id):
                cp = root / f"Settings/Glossary/{tid}.md"
                cp.write_bytes(cp.read_bytes() + b"\nmanual tamper\n")
            self.assertEqual(vault_api.glossary_check(root, now=FIXED_NOW)["status"], "needs_review")

            # Agent search still hides needs_review from status="active", whereas owner view shows each in its lifecycle tab
            sr_active = vault_api.glossary_search(root, {"status": "active", "query": "Release Gate"}, now=FIXED_NOW)
            self.assertEqual(sr_active["items"], [])
            for tab, expected_id in (("active", rg_id), ("proposed", prop_id), ("archived", arch_id)):
                ov = vault_api.glossary_owner_view(root, {"status": tab}, now=FIXED_NOW)
                by_id = {row["id"]: row for row in ov["items"]}
                self.assertIn(expected_id, by_id)
                self.assertEqual(by_id[expected_id]["status"], "needs_review")
                self.assertEqual(by_id[expected_id]["lifecycleStatus"], tab)

            # Pausing Glossary hides entries from glossary_search, while glossary_owner_view keeps items, total, and nextOffset
            rev2 = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            vault_api.glossary_owner_apply(root, {"action": "configure", "enabled": False}, rev2, now=FIXED_NOW)
            disabled_search = vault_api.glossary_search(root, {"status": "active"}, now=FIXED_NOW)
            self.assertEqual((disabled_search["status"], disabled_search["items"]), ("disabled", []))

            ov_paused = vault_api.glossary_owner_view(root, {"status": "active", "limit": 1, "offset": 0}, now=FIXED_NOW)
            self.assertFalse(ov_paused["enabled"])
            self.assertEqual(len(ov_paused["items"]), 1)
            self.assertEqual(ov_paused["total"], 4)
            self.assertEqual(ov_paused["nextOffset"], 1)
            ov_paused_prop = vault_api.glossary_owner_view(root, {"status": "proposed"}, now=FIXED_NOW)
            self.assertFalse(ov_paused_prop["enabled"])
            self.assertEqual([i["id"] for i in ov_paused_prop["items"]], [prop_id])

    def test_forget_cascade_plan_and_add_alias_visibility(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            seed_glossary_samples(root, ids)
            rev0 = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            dto_id = str(vault_api.glossary_owner_apply(root, {
                "action": "save", "term": "DTO", "definition": "Объект передачи данных.", "scope": "vault",
            }, rev0, now=FIXED_NOW)["id"])
            req_al = str(uuid.uuid4())
            pv = vault_api.glossary_preview(root, {
                "audience": "owner", "change": {"action": "add_alias", "targetTermId": dto_id, "aliases": ["D.T.O."], "question": "Add?"},
            }, now=FIXED_NOW)
            self.assertTrue(pv["dataOnly"])
            pr = vault_api.glossary_propose(root, {"audience": "owner", "revision": pv["revision"], "requestId": req_al, "change": pv["change"]}, now=FIXED_NOW)

            # GL-A10: add_alias visible in lookup, owner_view, and glossary_check counts["proposed"]
            lu = vault_api.glossary_lookup(root, {"terms": ["D.T.O."], "includeProposed": True}, now=FIXED_NOW)
            self.assertEqual((lu["status"], lu["matches"][0]["status"], lu["matches"][0]["targetTermId"]), ("ok", "proposed", dto_id))
            ov_prop = vault_api.glossary_owner_view(root, {"status": "proposed"}, now=FIXED_NOW)
            self.assertTrue(ov_prop["dataOnly"])
            self.assertIn(pr["id"], {r["id"] for r in ov_prop["items"]})
            self.assertEqual(ov_prop["counts"]["proposed"], 2)
            self.assertEqual(vault_api.glossary_check(root, now=FIXED_NOW)["counts"]["proposed"], 2)

            # GL-A01: preview(forget) returns forgetPlan, forget cascades to dependent queue & receipts
            fg_prev = vault_api.glossary_owner_preview(root, {"action": "forget", "id": dto_id}, ov_prop["revision"], now=FIXED_NOW)
            self.assertTrue(fg_prev["dataOnly"])
            self.assertEqual([d["id"] for d in fg_prev["forgetPlan"]["dependentProposals"]], [pr["id"]])
            fg_res = vault_api.glossary_owner_apply(root, {"action": "forget", "id": dto_id}, ov_prop["revision"], now=FIXED_NOW)
            self.assertTrue(fg_res["dataOnly"])
            self.assertEqual(vault_api.glossary_receipt(root, request_id=req_al, now=FIXED_NOW)["status"], "gone")
            self.assertNotIn(pr["id"], {r["id"] for r in vault_api.glossary_owner_proposals(root, now=FIXED_NOW)["items"]})
            with self.assertRaisesRegex(ValueError, "missing"):
                vault_api.glossary_owner_apply(root, {"action": "accept", "proposalId": pr["id"]}, fg_res["revision"], now=FIXED_NOW)

    def test_reconcile_live_truth_in_proposals_and_needs_review_blocks_fallback(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            seeded = seed_glossary_samples(root, ids)

            # GL-A04: tampered project ТТ blocks fallback to direction ТТ while preserving РГ
            cp_p = root / f"Settings/Glossary/{seeded['tt_proj_p']}.md"
            orig_p = cp_p.read_bytes()
            cp_p.write_bytes(orig_p + b"\ntamper\n")
            lu_nr = vault_api.glossary_lookup(root, {"terms": ["РГ", "ТТ"], "projectId": ids["P"]}, now=FIXED_NOW)
            self.assertEqual(lu_nr["status"], "needs_review")
            self.assertEqual([m["term"] for m in lu_nr["matches"]], ["Release Gate"])
            self.assertEqual(lu_nr["unknown"], [])
            self.assertEqual((lu_nr["needsReview"][0]["id"], lu_nr["needsReview"][0]["scope"]), (seeded["tt_proj_p"], "project"))
            vault_api.glossary_owner_apply(root, {"action": "reconcile", "id": seeded["tt_proj_p"], "mode": "restore_state"}, lu_nr["revision"], now=FIXED_NOW)

            # GL-A02: reconcile(accept_card) on proposed card updates proposals immediately at same revision
            pv = vault_api.glossary_preview(root, {
                "audience": "owner", "change": {"action": "save_term", "term": "XYZ", "definition": "Old", "question": "Old Q?", "scope": "vault"},
            }, now=FIXED_NOW)
            prop = vault_api.glossary_propose(root, {"audience": "owner", "revision": pv["revision"], "requestId": str(uuid.uuid4()), "change": pv["change"]}, now=FIXED_NOW)
            cp_x = root / f"Settings/Glossary/{prop['id']}.md"
            cp_x.write_bytes(cp_x.read_bytes().replace(b"Old Q?", b"New Q?").replace(b"\nOld\n", b"\nNew\n"))
            rev_d = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            rec = vault_api.glossary_owner_apply(root, {"action": "reconcile", "id": prop["id"], "mode": "accept_card"}, rev_d, now=FIXED_NOW)
            ov = vault_api.glossary_owner_view(root, {"status": "proposed"}, now=FIXED_NOW)
            ops = vault_api.glossary_owner_proposals(root, now=FIXED_NOW)
            self.assertEqual(ov["revision"], ops["revision"])
            self.assertEqual(next(i for i in ov["items"] if i["id"] == prop["id"])["definition"], "New")
            row_p = next(i for i in ops["items"] if i["id"] == prop["id"])
            self.assertEqual((row_p["definition"], row_p["question"]), ("New", "New Q?"))
            acc = vault_api.glossary_owner_apply(root, {"action": "accept", "proposalId": prop["id"]}, rec["revision"], now=FIXED_NOW)
            self.assertEqual(acc["item"]["definition"], "New")

    def test_dedup_attribution_in_place_edit_and_vault_scope_clear(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            seeded = seed_glossary_samples(root, ids)
            rg_id = seeded["release_gate"]

            # Stage 2: proposing the same proposed term in the same scope merges sources & auto-promotes to inbox
            p1 = vault_api.glossary_preview(root, {"audience": "owner", "change": {"action": "save_term", "term": "EC", "definition": "", "question": "Q1?", "sources": ["Notes/A.md"]}}, now=FIXED_NOW)
            req1 = str(uuid.uuid4())
            r1 = vault_api.glossary_propose(root, {"audience": "owner", "revision": p1["revision"], "requestId": req1, "change": p1["change"]}, now=FIXED_NOW)
            self.assertEqual(r1["visibility"], "backlog")
            p2 = vault_api.glossary_preview(root, {"audience": "owner", "change": {"action": "save_term", "term": "EC", "definition": "", "question": "Q2?", "sources": ["Notes/B.md"]}}, now=FIXED_NOW)
            r2 = vault_api.glossary_propose(root, {"audience": "owner", "revision": p2["revision"], "requestId": str(uuid.uuid4()), "change": p2["change"]}, now=FIXED_NOW)
            self.assertTrue(r2["deduplicated"])
            self.assertTrue(r2["merged"])
            self.assertEqual(r1["id"], r2["id"])
            self.assertEqual((r2["sourceCount"], r2["visibility"], r2["promotedToInbox"]), (2, "inbox", True))
            r1_dup = vault_api.glossary_propose(root, {"audience": "owner", "revision": p1["revision"], "requestId": req1, "change": p1["change"]}, now=FIXED_NOW)
            self.assertTrue(r1_dup["deduplicated"])
            with self.assertRaisesRegex(ValueError, "conflict"):
                vault_api.glossary_propose(root, {"audience": "owner", "revision": p1["revision"], "requestId": req1, "change": p2["change"]}, now=FIXED_NOW)

            # GL-A11: add_alias & merge_alias merge sources onto target card
            pa = vault_api.glossary_preview(root, {"audience": "owner", "change": {"action": "add_alias", "targetTermId": rg_id, "aliases": ["РГ-X"], "sources": ["Notes/Meeting.md"]}}, now=FIXED_NOW)
            ra = vault_api.glossary_propose(root, {"audience": "owner", "revision": pa["revision"], "requestId": str(uuid.uuid4()), "change": pa["change"]}, now=FIXED_NOW)
            rev = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            acc_a = vault_api.glossary_owner_apply(root, {"action": "accept", "proposalId": ra["id"]}, rev, now=FIXED_NOW)
            self.assertIn("Notes/Meeting.md", acc_a["item"]["sources"])
            m_res = vault_api.glossary_owner_apply(root, {"action": "merge_alias", "targetTermId": rg_id, "aliases": ["РГ-Y"], "sources": ["Notes/Retro.md"]}, acc_a["revision"], now=FIXED_NOW)
            self.assertIn("Notes/Retro.md", m_res["item"]["sources"])

            # GL-A12: save_term(targetTermId) in-place edit & clean reject (archive)
            pe = vault_api.glossary_preview(root, {"audience": "owner", "change": {"action": "save_term", "targetTermId": rg_id, "term": "Release Gate", "aliases": ["РГ"], "definition": "In-place.", "scope": "vault"}}, now=FIXED_NOW)
            self.assertEqual(pe["conflicts"], [])
            re_p = vault_api.glossary_propose(root, {"audience": "owner", "revision": pe["revision"], "requestId": str(uuid.uuid4()), "change": pe["change"]}, now=FIXED_NOW)
            rev_e = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            acc_e = vault_api.glossary_owner_apply(root, {"action": "accept", "proposalId": re_p["id"]}, rev_e, now=FIXED_NOW)
            self.assertEqual((acc_e["id"], acc_e["item"]["definition"]), (rg_id, "In-place."))
            pe2 = vault_api.glossary_preview(root, {"audience": "owner", "change": {"action": "save_term", "targetTermId": rg_id, "term": "Release Gate", "definition": "Rej.", "scope": "vault"}}, now=FIXED_NOW)
            re_p2 = vault_api.glossary_propose(root, {"audience": "owner", "revision": pe2["revision"], "requestId": str(uuid.uuid4()), "change": pe2["change"]}, now=FIXED_NOW)
            rev_r = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            rej = vault_api.glossary_owner_apply(root, {"action": "archive", "id": re_p2["id"]}, rev_r, now=FIXED_NOW)
            self.assertTrue(rej["changed"])

            # GL-A08 & GL-A18: proposals includes directions/projects & dataOnly; accept with scope="vault" clears scopeId
            props = vault_api.glossary_owner_proposals(root, now=FIXED_NOW)
            self.assertTrue(props["dataOnly"] and len(props["directions"]) >= 3 and len(props["projects"]) >= 4)
            pv_acc = vault_api.glossary_owner_preview(root, {"action": "accept", "proposalId": seeded["canary_proposed"], "scope": "vault", "definition": "Vault def."}, rej["revision"], now=FIXED_NOW)
            self.assertTrue(pv_acc["dataOnly"])
            acc_v = vault_api.glossary_owner_apply(root, {"action": "accept", "proposalId": seeded["canary_proposed"], "scope": "vault", "definition": "Vault def."}, rej["revision"], now=FIXED_NOW)
            self.assertEqual((acc_v["item"]["scope"], acc_v["item"]["scopeId"]), ("vault", None))
            self.assertTrue(acc_v["dataOnly"])

    def test_partial_restore_blocking_retry_after_drift_and_archive_cleanup(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            seeded = seed_glossary_samples(root, ids)
            tt_p, rg_id, tt_home = seeded["tt_proj_p"], seeded["release_gate"], seeded["tt_home"]

            # (a) Partial restore Direction 1: control.json has archived while <id>.json+<id>.md are active -> blocks IT fallback
            cp_p = root / f"Settings/Glossary/{tt_p}.md"
            sp_p = root / f"Settings/State/preferences/glossary/{tt_p}.json"
            active_md, active_st = cp_p.read_bytes(), sp_p.read_bytes()
            rev0 = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            vault_api.glossary_owner_apply(root, {"action": "archive", "id": tt_p}, rev0, now=FIXED_NOW)
            cp_p.write_bytes(active_md)
            sp_p.write_bytes(active_st)
            self.assertEqual(vault_api.glossary_check(root, now=FIXED_NOW)["status"], "needs_review")
            lu_pr = vault_api.glossary_lookup(root, {"terms": ["ТТ"], "projectId": ids["P"]}, now=FIXED_NOW)
            self.assertEqual((lu_pr["status"], lu_pr["matches"], lu_pr["unknown"]), ("needs_review", [], []))
            self.assertEqual(lu_pr["needsReview"][0]["id"], tt_p)

            # (b) glossary_propose idempotent retry with same requestId after target enters needs_review / archived
            req_al = str(uuid.uuid4())
            pv_al = vault_api.glossary_preview(root, {"audience": "owner", "change": {"action": "add_alias", "targetTermId": rg_id, "aliases": ["РГ-retry"]}}, now=FIXED_NOW)
            pr_al = vault_api.glossary_propose(root, {"audience": "owner", "revision": pv_al["revision"], "requestId": req_al, "change": pv_al["change"]}, now=FIXED_NOW)
            cp_rg = root / f"Settings/Glossary/{rg_id}.md"
            cp_rg.write_bytes(cp_rg.read_bytes() + b"\nmanual edit\n")
            retry_nr = vault_api.glossary_propose(root, {"audience": "owner", "revision": pv_al["revision"], "requestId": req_al, "change": pv_al["change"]}, now=FIXED_NOW)
            self.assertTrue(retry_nr["deduplicated"])
            self.assertEqual(retry_nr["id"], pr_al["id"])
            rev_rg = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            vault_api.glossary_owner_apply(root, {"action": "reconcile", "id": rg_id, "mode": "archive"}, rev_rg, now=FIXED_NOW)
            retry_arch = vault_api.glossary_propose(root, {"audience": "owner", "revision": pv_al["revision"], "requestId": req_al, "change": pv_al["change"]}, now=FIXED_NOW)
            self.assertTrue(retry_arch["deduplicated"])
            self.assertEqual(retry_arch["id"], pr_al["id"])

            # (c) Archiving an active term cleans up dependent queue proposals & marks their receipts gone (not target)
            req_h1, req_h2 = str(uuid.uuid4()), str(uuid.uuid4())
            pv_h1 = vault_api.glossary_preview(root, {"audience": "owner", "change": {"action": "add_alias", "targetTermId": tt_home, "aliases": ["ДТ"]}}, now=FIXED_NOW)
            pr_h1 = vault_api.glossary_propose(root, {"audience": "owner", "revision": pv_h1["revision"], "requestId": req_h1, "change": pv_h1["change"]}, now=FIXED_NOW)
            pv_h2 = vault_api.glossary_preview(root, {"audience": "owner", "change": {"action": "save_term", "targetTermId": tt_home, "term": "ТТ", "definition": "Новое дом.", "scope": "direction", "scopeId": ids["Home"]}}, now=FIXED_NOW)
            pr_h2 = vault_api.glossary_propose(root, {"audience": "owner", "revision": pv_h2["revision"], "requestId": req_h2, "change": pv_h2["change"]}, now=FIXED_NOW)
            rev_h = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            arch_h = vault_api.glossary_owner_apply(root, {"action": "archive", "id": tt_home}, rev_h, now=FIXED_NOW)
            self.assertEqual(arch_h["item"]["status"], "archived")
            prop_ids = {r["id"] for r in vault_api.glossary_owner_proposals(root, now=FIXED_NOW)["items"]}
            self.assertNotIn(pr_h1["id"], prop_ids)
            self.assertNotIn(pr_h2["id"], prop_ids)
            self.assertEqual(vault_api.glossary_receipt(root, request_id=req_h1, now=FIXED_NOW)["status"], "gone")
            self.assertEqual(vault_api.glossary_receipt(root, request_id=req_h2, now=FIXED_NOW)["status"], "gone")


if __name__ == "__main__":
    unittest.main()
