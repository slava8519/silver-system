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

            # 3. Restoring archived card back to active works cleanly and drops reviewedDigest
            rev_ok = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            rest = vault_api.glossary_owner_apply(root, {"action": "restore", "id": prop_id}, rev_ok, now=FIXED_NOW)
            self.assertEqual(rest["item"]["status"], "active")
            chk_restored = vault_api.glossary_check(root, now=FIXED_NOW)
            self.assertEqual(chk_restored["status"], "ok")
            self.assertEqual(chk_restored["issues"], [])

            # Editing restored active card via save and externally behaves cleanly
            saved = vault_api.glossary_owner_apply(root, {
                "action": "save", "id": prop_id, "term": "Канарейка", "aliases": ["Канареечный выкат"],
                "definition": "Поэтапный процентный релиз.", "scope": "direction", "scopeId": ids["IT"],
            }, rest["revision"], now=FIXED_NOW)
            self.assertEqual(saved["item"]["status"], "active")
            self.assertEqual(vault_api.glossary_check(root, now=FIXED_NOW)["status"], "ok")
            card_p.write_bytes(card_p.read_bytes() + b"\n<!-- drift -->\n")
            self.assertEqual(vault_api.glossary_check(root, now=FIXED_NOW)["status"], "needs_review")

            # Reconcile accept_card on active term then save keeps check clean (no stale reviewedDigest)
            valid_edit = orig_bytes + "Внешнее определение.\n".encode("utf-8")
            card_p.write_bytes(valid_edit)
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


if __name__ == "__main__":
    unittest.main()
