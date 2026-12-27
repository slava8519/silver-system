"""Storage, schema validation, tamper detection, legacy P5, and privacy tests for Glossary v2."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
import uuid

from second_brain.core import storage
from second_brain.personalization import api as p_api
from second_brain.personalization import glossary_model as g_model
from second_brain.personalization import glossary_schemas as g_schemas
from second_brain.vault import api as vault_api
from second_brain.vault import ops_visibility

if __package__:
    from .glossary_fixture import FIXED_NOW, build_glossary_vault, seed_glossary_samples
else:
    from glossary_fixture import FIXED_NOW, build_glossary_vault, seed_glossary_samples


class GlossaryStorageTests(unittest.TestCase):
    def test_empty_vault_zero_writes_and_under_2ms(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root = fx["root"]

            # Warm up any lazy Python imports, then measure empty-vault read-only fast paths
            self.assertEqual(vault_api.glossary_lookup(root, {"terms": ["Release Gate"]}, now=FIXED_NOW)["status"], "none")
            t0 = time.perf_counter()
            res_l = vault_api.glossary_lookup(root, {"terms": ["Release Gate", "РГ"]}, now=FIXED_NOW)
            res_s = vault_api.glossary_search(root, now=FIXED_NOW)
            res_c = vault_api.glossary_check(root, now=FIXED_NOW)
            res_v = vault_api.glossary_owner_view(root, now=FIXED_NOW)
            res_r = vault_api.glossary_receipt(root, {"audience": "owner", "requestId": str(uuid.uuid4())}, now=FIXED_NOW)
            res_p = vault_api.glossary_preview(root, {"audience": "owner", "change": {"action": "save_term", "term": "Термин", "definition": "Значение."}}, now=FIXED_NOW)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            self.assertEqual(res_l["status"], "none")
            self.assertEqual(res_l["unknown"], ["Release Gate", "РГ"])
            self.assertTrue(res_l["dataOnly"])
            self.assertEqual(res_s["status"], "none")
            self.assertEqual(res_c["status"], "ok")
            self.assertEqual(res_c["legacyP5Count"], 0)
            self.assertEqual(res_v["counts"], {"active": 0, "proposed": 0, "archived": 0})
            self.assertEqual(res_r["status"], "missing")
            self.assertEqual(res_p["status"], "preview")
            self.assertFalse((root / "Settings/Glossary").exists())
            self.assertFalse((root / "Settings/State/preferences/glossary").exists())
            self.assertLessEqual(elapsed_ms, 10.0)

            t_lookup = time.perf_counter()
            vault_api.glossary_lookup(root, {"terms": ["Release Gate"]}, now=FIXED_NOW)
            lookup_ms = (time.perf_counter() - t_lookup) * 1000.0
            self.assertLessEqual(lookup_ms, 2.0, f"empty_ms={lookup_ms:.3f}")

    def test_normalization_preserves_yo_and_strict_field_validation(self) -> None:
        self.assertEqual(g_model.norm_term("  Ёлка   и\tелка  "), "ёлка и елка")
        self.assertNotEqual(g_model.norm_term("ёлка"), g_model.norm_term("елка"))
        self.assertEqual(g_model.norm_term("Ｆｏｏ  Ｂａｒ"), "foo bar")

        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            g_model.validate_term("")
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            g_model.validate_term("x" * 97)
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            g_model.validate_term("line1\nline2")
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            g_model.validate_aliases(["A", "a"], term_norm="term")
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            g_model.validate_aliases(["Release Gate"], term_norm="release gate")
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            g_model.validate_aliases([f"a{i}" for i in range(33)])
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            g_model.validate_definition("", allow_empty=False)
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            g_model.validate_definition("x" * 1501)
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            g_model.validate_definition("bad\r\nline")
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            g_model.validate_output_form("x" * 501)
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            g_model.validate_question("x" * 301)
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            g_model.validate_sources([f"s{i}" for i in range(13)])
        with self.assertRaisesRegex(ValueError, "invalid_scope"):
            g_model.validate_scope("vault", "some-id")
        with self.assertRaisesRegex(ValueError, "invalid_scope"):
            g_model.validate_scope("direction", None)

        # Forbidden legacy fields / H1 mismatch / BOM / CRLF rejected on card parse
        tid = str(uuid.uuid4())
        valid_bytes = g_model.serialize_glossary_card({
            "id": tid, "term": "Release Gate", "aliases": ["РГ"], "definition": "Описание.",
            "outputForm": "Release Gate", "question": None, "sources": ["Notes/A.md"], "scope": "vault", "scopeId": None,
        })
        parsed = g_model.parse_glossary_card(valid_bytes, expected_id=tid)
        self.assertEqual(parsed["term"], "Release Gate")
        for bad in (
            b"\xef\xbb\xbf" + valid_bytes,
            valid_bytes.replace(b"\n", b"\r\n"),
            valid_bytes.replace(b"# Release Gate", b"# Wrong H1"),
            valid_bytes.replace(b'scope: "vault"\n', b'scope: "vault"\nmeaning: "x"\n'),
        ):
            with self.assertRaisesRegex(ValueError, "invalid_fields"):
                g_model.parse_glossary_card(bad, expected_id=tid)

    def test_manual_edit_needs_review_and_tamper_detection(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root = fx["root"]
            ids = seed_glossary_samples(root, fx["ids"])
            rg_id = ids["release_gate"]
            card_p = root / f"Settings/Glossary/{rg_id}.md"
            state_p = root / f"Settings/State/preferences/glossary/{rg_id}.json"

            # Manual edit in Obsidian -> needs_review, blocks mutating save/archive until reconcile
            orig_bytes = card_p.read_bytes()
            card_p.write_bytes(orig_bytes.replace("в прод.".encode("utf-8"), "в продакшн (ручная правка).".encode("utf-8")))
            chk = vault_api.glossary_check(root, now=FIXED_NOW)
            self.assertEqual(chk["status"], "needs_review")
            self.assertIn("glossary.changed_card", {i["code"] for i in chk["issues"]})
            self.assertIn("glossary.changed_card", p_api.check(root))

            rev = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            with self.assertRaisesRegex(ValueError, "needs_review"):
                vault_api.glossary_owner_apply(root, {"action": "archive", "id": rg_id}, rev, now=FIXED_NOW)

            # Reconcile restore_state reverts card to approvedDigest bytes cleanly
            vault_api.glossary_owner_apply(root, {"action": "reconcile", "id": rg_id, "mode": "restore_state"}, rev, now=FIXED_NOW)
            self.assertEqual(card_p.read_bytes(), orig_bytes)
            self.assertEqual(vault_api.glossary_check(root, now=FIXED_NOW)["status"], "ok")

            # Missing card -> missing_card
            card_p.unlink()
            self.assertIn("glossary.missing_card", p_api.check(root))
            card_p.write_bytes(orig_bytes)

            # Missing state -> missing_state
            orig_state = state_p.read_bytes()
            state_p.unlink()
            self.assertIn("glossary.missing_state", p_api.check(root))
            state_p.write_bytes(orig_state)

            # Symlink inside Settings/Glossary -> damaged
            sym = root / f"Settings/Glossary/{uuid.uuid4()}.md"
            sym.symlink_to(card_p)
            self.assertEqual(vault_api.glossary_check(root, now=FIXED_NOW)["status"], "damaged")
            self.assertEqual(vault_api.glossary_lookup(root, {"terms": ["Release Gate"]}, now=FIXED_NOW)["status"], "damaged")
            sym.unlink()

    def test_legacy_p5_non_fatal_diagnostic_and_privacy_barrier(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root = fx["root"]
            seed_glossary_samples(root, fx["ids"])

            # Seed legacy P5 files: Preferences/*.md, Workflows/<uuid>.md, v1 Glossary/<uuid>.md
            pref = root / "Settings/Preferences/legacy.md"
            pref.parent.mkdir(parents=True, exist_ok=True)
            pref.write_text("---\ntype: preference\nschema_version: 1\n---\n# Legacy\n", encoding="utf-8")
            wf = root / f"Settings/Workflows/{uuid.uuid4()}.md"
            wf.parent.mkdir(parents=True, exist_ok=True)
            wf.write_text("---\ntype: preference\nschema_version: 1\n---\n# Old Workflow\n", encoding="utf-8")
            v1_gl = root / f"Settings/Glossary/{uuid.uuid4()}.md"
            v1_gl.write_text('---\ntype: "preference"\nschema_version: 1\noperation: "glossary"\n---\n# OldTerm\n', encoding="utf-8")

            chk = vault_api.glossary_check(root, now=FIXED_NOW)
            self.assertEqual(chk["status"], "ok")
            self.assertEqual(chk["issues"], [])
            self.assertEqual(chk["legacyP5Count"], 3)
            self.assertEqual(p_api.check(root), [])

            vc = vault_api.check_vault(root)
            self.assertEqual(vc["status"], "ok")
            self.assertEqual(vc["sync"]["damaged"], 0)
            self.assertIn("glossary.legacy_p5", {w["code"] for w in vc.get("warnings", [])})

            # Privacy barrier: glossary_term & Glossary paths are strictly private
            policy = ops_visibility.VaultVisibilityPolicy(root)
            self.assertTrue(policy.is_operation_private({"targetKind": "glossary_term", "entries": []}))
            self.assertTrue(ops_visibility.is_private_path("Settings/Glossary/abc.md"))
            self.assertTrue(ops_visibility.is_private_path("Settings/State/preferences/glossary/control.json"))

            # Vault check classifies glossary.changed_card as drift (not damaged)
            rg_id = vault_api.glossary_search(root, query="Release Gate", now=FIXED_NOW)["items"][0]["id"]
            cp = root / f"Settings/Glossary/{rg_id}.md"
            cp.write_bytes(cp.read_bytes() + b"\nextra\n")
            vc_drift = vault_api.check_vault(root)
            self.assertEqual(vc_drift["status"], "issues")
            self.assertEqual(vc_drift["sync"]["drift"], 1)
            self.assertEqual(vc_drift["sync"]["damaged"], 0)
            # Legacy P5 files were never deleted automatically
            self.assertTrue(pref.exists() and wf.exists() and v1_gl.exists())

    def test_gl_a05_state_mismatch_partial_restore_and_queue_parity(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            seeded = seed_glossary_samples(root, ids)
            rg_id = seeded["release_gate"]
            ctrl_p = root / g_model.GLOSSARY_CONTROL_PATH
            state_p = root / f"Settings/State/preferences/glossary/{rg_id}.json"

            # Save pre-archive active snapshots of state & control, then archive Release Gate
            active_state_bytes = state_p.read_bytes()
            active_ctrl_bytes = ctrl_p.read_bytes()
            rev0 = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            arch = vault_api.glossary_owner_apply(root, {"action": "archive", "id": rg_id}, rev0, now=FIXED_NOW)
            archived_state_bytes = state_p.read_bytes()
            archived_ctrl_bytes = ctrl_p.read_bytes()

            # 1. Partial restore: restore <id>.json (active) while control.json has archived
            state_p.write_bytes(active_state_bytes)
            chk1 = vault_api.glossary_check(root, now=FIXED_NOW)
            self.assertEqual(chk1["status"], "needs_review")
            self.assertIn("glossary.state_mismatch", {i["code"] for i in chk1["issues"]})
            lu1 = vault_api.glossary_lookup(root, {"terms": ["Release Gate"]}, now=FIXED_NOW)
            self.assertEqual(lu1["matches"], [])
            vc1 = vault_api.check_vault(root)
            self.assertEqual(vc1["status"], "issues")
            self.assertGreaterEqual(vc1["sync"]["drift"], 1)
            self.assertEqual(vc1["sync"]["damaged"], 0)

            # 2. Reverse partial restore: restore control.json (active) while <id>.json is archived
            state_p.write_bytes(archived_state_bytes)
            ctrl_p.write_bytes(active_ctrl_bytes)
            chk2 = vault_api.glossary_check(root, now=FIXED_NOW)
            self.assertEqual(chk2["status"], "needs_review")
            self.assertIn("glossary.state_mismatch", {i["code"] for i in chk2["issues"]})
            lu2 = vault_api.glossary_lookup(root, {"terms": ["Release Gate"]}, now=FIXED_NOW)
            self.assertEqual((lu2["status"], lu2["matches"]), ("needs_review", []))

            # 3. Tamper stateDigest in control["members"]
            state_p.write_bytes(active_state_bytes)
            ctrl_bad_dig = json.loads(active_ctrl_bytes.decode("utf-8"))
            ctrl_bad_dig["members"][rg_id]["stateDigest"] = "f" * 64
            ctrl_bad_dig["seal"] = g_model.glossary_digest({k: v for k, v in ctrl_bad_dig.items() if k != "seal"})
            ctrl_p.write_bytes(g_schemas.serialize_glossary_json(ctrl_bad_dig))
            self.assertIn("glossary.state_mismatch", {i["code"] for i in vault_api.glossary_check(root, now=FIXED_NOW)["issues"]})

            # Reconcile restore_state resynchronizes control["members"] cleanly
            rev_rec = vault_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            vault_api.glossary_owner_apply(root, {"action": "reconcile", "id": rg_id, "mode": "restore_state"}, rev_rec, now=FIXED_NOW)
            self.assertEqual(vault_api.glossary_check(root, now=FIXED_NOW)["status"], "ok")

            # 4. proposalsQueue parity mismatch: dangling targetTermId in queue
            ctrl_q = json.loads(ctrl_p.read_text(encoding="utf-8"))
            ctrl_q["proposalsQueue"].append({
                "proposalId": str(uuid.uuid4()), "action": "save_term", "targetTermId": str(uuid.uuid4()),
                "term": "Ghost", "aliases": [], "definition": "Updated.", "outputForm": None, "question": None,
                "sources": [], "scope": "vault", "scopeId": None, "requestId": str(uuid.uuid4()), "proposedAt": FIXED_NOW,
            })
            ctrl_q["seal"] = g_model.glossary_digest({k: v for k, v in ctrl_q.items() if k != "seal"})
            ctrl_p.write_bytes(g_schemas.serialize_glossary_json(ctrl_q))
            self.assertIn("glossary.state_mismatch", {i["code"] for i in vault_api.glossary_check(root, now=FIXED_NOW)["issues"]})
            ctrl_p.write_bytes(archived_ctrl_bytes)
            state_p.write_bytes(archived_state_bytes)
            self.assertEqual(arch["item"]["status"], "archived")

    def test_gl_a09_malformed_cards_manual_edit_and_missing_state(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            seeded = seed_glossary_samples(root, ids)
            tt_it_id, rg_id = seeded["tt_it"], seeded["release_gate"]
            tt_cp = root / f"Settings/Glossary/{tt_it_id}.md"
            rg_cp = root / f"Settings/Glossary/{rg_id}.md"
            rg_sp = root / f"Settings/State/preferences/glossary/{rg_id}.json"

            # 1. Valid manual edit retains fields + exposes snapshot & edited
            tt_orig = tt_cp.read_bytes()
            tt_cp.write_bytes(tt_orig.replace("инженерного времени.".encode("utf-8"), "инженерного времени (правка).".encode("utf-8")))
            ov1 = vault_api.glossary_owner_view(root, {"status": "all"}, now=FIXED_NOW)
            tt_row = next(r for r in ov1["items"] if r["id"] == tt_it_id)
            self.assertEqual((tt_row["term"], tt_row["status"]), ("ТТ", "needs_review"))
            self.assertEqual(tt_row["aliases"], ["тайм трекер"])
            self.assertIn("(правка)", tt_row["definition"])
            self.assertEqual(tt_row["snapshot"]["definition"], "Внутренний учёт инженерного времени.")
            self.assertEqual(tt_row["edited"]["definition"], "Внутренний учёт инженерного времени (правка).")
            vault_api.glossary_owner_apply(root, {"action": "reconcile", "id": tt_it_id, "mode": "restore_state"}, ov1["revision"], now=FIXED_NOW)

            # 2. Malformed YAML (aliases: 42, sources: 123) never raises TypeError & keeps healthy rows accessible
            rg_orig = rg_cp.read_bytes()
            rg_mal = rg_orig.replace(b'aliases: ["', b'aliases: 42\n_x: ["').replace(b'sources: ["', b'sources: 123\n_y: ["')
            rg_cp.write_bytes(rg_mal)
            sr_all = vault_api.glossary_search(root, {"status": "all"}, now=FIXED_NOW)
            sr_act = vault_api.glossary_search(root, {"status": "active"}, now=FIXED_NOW)
            ov_mal = vault_api.glossary_owner_view(root, {"status": "all"}, now=FIXED_NOW)
            rg_view = next(r for r in ov_mal["items"] if r["id"] == rg_id)
            self.assertEqual(rg_view["status"], "needs_review")
            self.assertEqual(rg_view["edited"]["aliases"], [])
            self.assertEqual(rg_view["aliases"], ["релиз гейт", "гейт релиза", "РГ"])
            self.assertGreaterEqual(sr_all["total"], 5)
            self.assertIn("Изо Е Супер", {r["term"] for r in sr_act["items"]})
            rg_cp.write_bytes(rg_orig)

            # 3. Missing <id>.json surfaces missingState=True, supports accept_card & forget, rejects restore_state
            rg_sp.unlink()
            ov_ms = vault_api.glossary_owner_view(root, {"status": "all"}, now=FIXED_NOW)
            ms_row = next(r for r in ov_ms["items"] if r["id"] == rg_id)
            self.assertTrue(ms_row["missingState"])
            self.assertEqual(ms_row["status"], "needs_review")
            with self.assertRaisesRegex(ValueError, "invalid_transition"):
                vault_api.glossary_owner_apply(root, {"action": "reconcile", "id": rg_id, "mode": "restore_state"}, ov_ms["revision"], now=FIXED_NOW)
            acc = vault_api.glossary_owner_apply(root, {"action": "reconcile", "id": rg_id, "mode": "accept_card"}, ov_ms["revision"], now=FIXED_NOW)
            self.assertFalse(acc["item"]["missingState"])
            self.assertTrue(rg_sp.exists())
            self.assertEqual(vault_api.glossary_check(root, now=FIXED_NOW)["status"], "ok")

            # Delete state JSON again + forget removes card cleanly
            rg_sp.unlink()
            rev_f = vault_api.glossary_owner_view(root, {"status": "all"}, now=FIXED_NOW)["revision"]
            vault_api.glossary_owner_apply(root, {"action": "forget", "id": rg_id}, rev_f, now=FIXED_NOW)
            self.assertFalse(rg_cp.exists())

    def test_gl_a15_broken_scope_restore_state_and_check_parity(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_glossary_vault(Path(tmp) / "vault")
            root, ids = fx["root"], fx["ids"]
            seeded = seed_glossary_samples(root, ids)
            tt_p_id = seeded["tt_proj_p"]
            tt_p_cp = root / f"Settings/Glossary/{tt_p_id}.md"
            orig_bytes = tt_p_cp.read_bytes()

            # Delete project P externally -> glossary_check & p_api.check both report glossary.invalid_scope
            Path(storage.find_record(root, ids["P"])).unlink()
            chk = vault_api.glossary_check(root, now=FIXED_NOW)
            self.assertEqual(chk["status"], "needs_review")
            self.assertIn("glossary.invalid_scope", {i["code"] for i in chk["issues"]})
            self.assertIn("glossary.invalid_scope", p_api.check(root))

            # Tamper card + reconcile(restore_state) while project is still missing -> snapshot restored, brokenScope kept
            tt_p_cp.write_bytes(orig_bytes + b"\n<!-- tampered -->\n")
            rev = vault_api.glossary_owner_view(root, {"status": "all"}, now=FIXED_NOW)["revision"]
            res = vault_api.glossary_owner_apply(root, {"action": "reconcile", "id": tt_p_id, "mode": "restore_state"}, rev, now=FIXED_NOW)
            self.assertEqual(tt_p_cp.read_bytes(), orig_bytes)
            self.assertTrue(res["item"]["brokenScope"])
            self.assertIn("glossary.invalid_scope", {i["code"] for i in vault_api.glossary_check(root, now=FIXED_NOW)["issues"]})
            self.assertIn("glossary.invalid_scope", p_api.check(root))


if __name__ == "__main__":
    unittest.main()
