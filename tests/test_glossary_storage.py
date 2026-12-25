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


if __name__ == "__main__":
    unittest.main()
