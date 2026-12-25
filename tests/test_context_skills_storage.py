"""CS2.C black-box storage, serialization, isolation, and integrity tests (A01, A07, A11)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import uuid

from second_brain.catalog import api as catalog
from second_brain.core import storage
from second_brain.personalization import api as p_api
from second_brain.search import api as search
from second_brain.vault import api as vault_api
from second_brain.vault import egress_policy, ops_visibility, vault_check

if __package__:
    from .context_skills_fixture import FIXED_NOW, build_context_skills_vault
else:
    from context_skills_fixture import FIXED_NOW, build_context_skills_vault

UUID_A = "a781aab8-82ab-46fc-9e03-b693ae843c0c"
UUID_B = "c2d6639e-ea3a-49ba-bfd0-b3752f84bc3a"
UUID_C = "9b2a4d6e-3c1f-4e8a-8a7b-1234567890ab"
CANARY = "ctxsynthcanary991"


def _fixed_clock(moment_utc: str) -> type[datetime]:
    moment = datetime.strptime(moment_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: object = None) -> _Clock:
            dt = moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)  # type: ignore[arg-type]
            return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)

    return _Clock


def _sample_skill_card(*, title: str = "Готовность 🚀", body: str = "Строка 1.\nСтрока 2 🔍") -> dict[str, object]:
    return {
        "type": "context_skill",
        "schema_version": 1,
        "id": UUID_A,
        "version": 1,
        "title": title,
        "body": body,
    }


def _sample_binding_card(
    *,
    target: dict[str, object] | None = None,
    condition: str | None = "Когда сравниваем выпуск 📊",
    group: str | None = "релиз-🚀",
    valid_until: str | None = "2026-06-01T00:00:00Z",
) -> dict[str, object]:
    card: dict[str, object] = {
        "type": "context_binding",
        "schema_version": 1,
        "id": UUID_B,
        "version": 1,
        "skillId": UUID_A,
        "target": target or {"kind": "project", "id": "p-mobile"},
        "coverage": "subtree",
        "operations": ["report", "analyze"],
        "purpose": "owner",
        "match": "when" if condition is not None else "always",
        "order": 100,
    }
    if condition is not None:
        card["condition"] = condition
    if group is not None:
        card["group"] = group
    if valid_until is not None:
        card["validUntil"] = valid_until
    return card


def _assert_lf_no_bom_single_trailing(tc: unittest.TestCase, raw: bytes) -> None:
    tc.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
    tc.assertNotIn(b"\r", raw)
    tc.assertTrue(raw.endswith(b"\n"))
    tc.assertFalse(raw.endswith(b"\n\n"))
    raw.decode("utf-8", errors="strict")


class ContextSkillsStorageTests(unittest.TestCase):
    def _apply(self, root: Path, payload: dict[str, object]) -> dict[str, object]:
        rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
        return vault_api.context_apply_owner_action(root, payload, expected_revision=rev, now=FIXED_NOW)

    def _seed_pair(self, root: Path, *, title: str = "Релизный навык", body: str = "Проверить риски.",
                   condition: str = "Когда проверяем релиз", target: dict[str, object] | None = None,
                   group: str = "release") -> tuple[str, str]:
        res = self._apply(root, {
            "action": "save_pair",
            "skill": {"title": title, "body": body},
            "binding": {
                "target": target or {"kind": "vault"},
                "coverage": "subtree",
                "operations": ["analyze"],
                "purpose": "owner",
                "match": "when",
                "condition": condition,
                "group": group,
                "order": 10,
            },
        })
        affected = {row["kind"]: row["id"] for row in res["affected"]}
        return affected["context_skill"], affected["context_binding"]

    def test_card_round_trip_unicode_and_boundary_lengths(self) -> None:
        skill = _sample_skill_card(title="Т" * 96, body="ж" * 4096)  # 8192 UTF-8 bytes
        raw_skill = p_api.serialize_context_card(skill)
        _assert_lf_no_bom_single_trailing(self, raw_skill)
        self.assertEqual(p_api.parse_context_card(raw_skill), skill)
        self.assertIn(f"# {'Т' * 96}\n\n{'ж' * 4096}\n".encode("utf-8"), raw_skill)

        binding = _sample_binding_card(condition="у" * 240, group="г" * 64)
        raw_binding = p_api.serialize_context_card(binding)
        _assert_lf_no_bom_single_trailing(self, raw_binding)
        parsed_binding = p_api.parse_context_card(raw_binding)
        self.assertEqual(parsed_binding["operations"], ["analyze", "report"])
        self.assertEqual(parsed_binding["condition"], "у" * 240)
        self.assertEqual(parsed_binding["group"], "г" * 64)
        self.assertIn(f"# Связанный навык\n\n[[Settings/Workflows/Context/Skills/{UUID_A}]]\n".encode("utf-8"), raw_binding)

        prop_pair = {
            "type": "context_proposal",
            "schema_version": 1,
            "id": UUID_C,
            "change": {
                "action": "save_pair",
                "skill": {"title": "Проба №1 🧪", "body": "Разделить замеры 2ч и 24ч.\nПроверить стойкость 🌸"},
                "binding": {
                    "target": {"kind": "source", "id": "env-blue", "sourceKey": "metrics"},
                    "coverage": "self", "operations": ["*"], "purpose": "deliverable",
                    "match": "always", "order": 0,
                },
            },
        }
        raw_pair = p_api.serialize_context_card(prop_pair)
        _assert_lf_no_bom_single_trailing(self, raw_pair)
        fm_line = next(ln for ln in raw_pair.decode("utf-8").splitlines() if ln.startswith("change:"))
        self.assertNotIn("Разделить замеры", fm_line)
        self.assertEqual(p_api.parse_context_card(raw_pair)["change"]["skill"]["body"],
                         "Разделить замеры 2ч и 24ч.\nПроверить стойкость 🌸")

        prop_bind = {
            "type": "context_proposal",
            "schema_version": 1,
            "id": UUID_C,
            "change": {
                "action": "save_binding",
                "binding": {
                    "skillId": UUID_A, "target": {"kind": "report_template", "id": "monthly", "version": 2},
                    "coverage": "self", "operations": ["report"], "purpose": "owner", "match": "always", "order": 999,
                },
            },
        }
        raw_pb = p_api.serialize_context_card(prop_bind)
        _assert_lf_no_bom_single_trailing(self, raw_pb)
        self.assertIn(f"# context_proposal\n\n[[Settings/Workflows/Context/Skills/{UUID_A}]]\n".encode("utf-8"), raw_pb)
        self.assertEqual(p_api.parse_context_card(raw_pb)["change"]["binding"]["target"],
                         {"kind": "report_template", "id": "monthly", "version": 2})

    def test_reject_malformed_cards_boundaries_and_injections(self) -> None:
        valid_skill = p_api.serialize_context_card(_sample_skill_card())
        valid_binding = p_api.serialize_context_card(_sample_binding_card())

        bad_raw_cases: list[tuple[str, bytes]] = [
            ("bom", b"\xef\xbb\xbf" + valid_skill),
            ("crlf", valid_skill.replace(b"\n", b"\r\n")),
            ("no_trailing_lf", valid_skill[:-1]),
            ("double_trailing_lf", valid_skill + b"\n"),
            ("missing_blank_after_h1", valid_skill.replace("# Готовность 🚀\n\n".encode("utf-8"), "# Готовность 🚀\n".encode("utf-8"))),
            ("nul_byte", valid_skill.replace(b"1.", b"1.\x00")),
            ("dup_fm_key", valid_skill.replace(b'title: ', b'title: "dup"\ntitle: ', 1)),
            ("unknown_fm_key", valid_skill.replace(b"---\n#", b"extra: 1\n---\n#", 1)),
            ("nan_order", valid_binding.replace(b"order: 100", b"order: NaN")),
            ("inf_order", valid_binding.replace(b"order: 100", b"order: Infinity")),
            ("neg_inf_order", valid_binding.replace(b"order: 100", b"order: -Infinity")),
            ("bool_version", valid_skill.replace(b"version: 1", b"version: true")),
            ("bool_order", valid_binding.replace(b"order: 100", b"order: false")),
            ("dup_json_target", valid_binding.replace(b'{"id":"p-mobile","kind":"project"}', b'{"kind":"vault","kind":"project"}')),
            ("path_traversal_id", valid_skill.replace(UUID_A.encode(), b"../escape")),
            ("control_char_body", valid_skill.replace(b"1.", b"1.\x07")),
            ("h1_mismatch", valid_skill.replace("# Готовность".encode("utf-8"), "# Другое".encode("utf-8"))),
            ("link_mismatch", valid_binding.replace(f"Skills/{UUID_A}".encode(), f"Skills/{UUID_C}".encode())),
        ]
        for name, raw in bad_raw_cases:
            with self.subTest(raw_case=name), self.assertRaises(ValueError):
                p_api.parse_context_card(raw)

        bad_skill_dicts: list[tuple[str, dict[str, object]]] = [
            ("title_97", _sample_skill_card(title="T" * 97)),
            ("title_ctrl", _sample_skill_card(title="Bad\u2028Line")),
            ("body_8193_ascii", _sample_skill_card(body="a" * 8193)),
            ("body_8193_utf8", _sample_skill_card(body="ж" * 4096 + "a")),
            ("body_8193_emoji", _sample_skill_card(body="🚀" * 2048 + "a")),
            ("body_trailing_nl", _sample_skill_card(body="ok\n")),
            ("body_nul", _sample_skill_card(body="ok\x00")),
        ]
        for name, card in bad_skill_dicts:
            with self.subTest(skill_case=name), self.assertRaises(ValueError):
                p_api.serialize_context_card(card)

        bad_binding_fields: list[tuple[str, dict[str, object]]] = [
            ("cond_241", {"condition": "c" * 241}),
            ("cond_ctrl", {"condition": "bad\x1fcond"}),
            ("group_65", {"group": "g" * 65}),
            ("group_uuid_lower", {"group": UUID_A}),
            ("group_uuid_upper", {"group": UUID_A.upper()}),
            ("group_spaces", {"group": "   "}),
            ("order_bool", {"order": True}),
            ("order_1000", {"order": 1000}),
            ("target_vault_id", {"target": {"kind": "vault", "id": "x"}}),
            ("target_source_no_key", {"target": {"kind": "source", "id": "e1"}}),
            ("target_source_bad_key", {"target": {"kind": "source", "id": "e1", "sourceKey": "bad key!"}}),
            ("target_tmpl_ver_0", {"target": {"kind": "report_template", "id": "t1", "version": 0}}),
            ("target_tmpl_ver_bool", {"target": {"kind": "report_template", "id": "t1", "version": True}}),
            ("target_unknown", {"target": {"kind": "unknown_kind", "id": "x"}}),
            ("target_extra_key", {"target": {"kind": "project", "id": "p1", "extra": 1}}),
            ("target_traversal", {"target": {"kind": "project", "id": "p1\x00/.."}}),
        ]
        for name, patch_fields in bad_binding_fields:
            base = _sample_binding_card()
            base.update(patch_fields)
            with self.subTest(binding_case=name), self.assertRaises(ValueError):
                p_api.serialize_context_card(base)

        for bad_vu in ("2026-05-10T12:00:00Z", "2026-05-10T11:59:59Z", "2026-05-10T12:00:00.000Z", "2026-05-10T12:00:00+00:00"):
            with self.subTest(valid_until=bad_vu), self.assertRaises(ValueError):
                p_api.validate_binding_fields({
                    "skillId": UUID_A, "target": {"kind": "vault"}, "operations": ["analyze"],
                    "match": "always", "validUntil": bad_vu,
                }, now=FIXED_NOW, require_future=True)

    def test_empty_vault_reads_create_zero_files_and_default_enabled(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            before = {p.relative_to(root).as_posix() for p in root.rglob("*")}

            chk = vault_api.context_check(root)
            self.assertEqual(chk["status"], "ok")
            self.assertTrue(chk["complete"])
            self.assertEqual(chk["issues"], [])

            view = vault_api.context_owner_view(root)
            self.assertTrue(view["enabled"])
            self.assertTrue(view["proposals"])
            self.assertEqual(view["total"], 0)
            self.assertEqual(view["items"], [])

            self.assertEqual(p_api.check(root), [])
            self.assertFalse((root / "Settings/Workflows/Context").exists())
            self.assertFalse((root / "Settings/State/preferences/context").exists())
            after = {p.relative_to(root).as_posix() for p in root.rglob("*")}
            self.assertEqual(before, after)

    def test_tamper_missing_pair_and_vault_check_mapping(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, bid = self._seed_pair(root, target=fx["targets"]["P"])

            clean = vault_api.check_vault(root)
            self.assertTrue(clean["sync"]["complete"], clean)
            self.assertEqual(clean["sync"]["anomalies"], 0, clean)
            self.assertFalse(any(i["code"] == "state.unreadable" for i in clean["issues"]["items"]))

            skill_md = root / f"Settings/Workflows/Context/Skills/{sid}.md"
            bind_md = root / f"Settings/Workflows/Context/Bindings/{bid}.md"
            ver_md = root / f"Settings/Workflows/Context/Versions/{sid}/1.md"
            ctrl_json = root / "Settings/State/preferences/context/control.json"
            orig_skill = skill_md.read_bytes()
            orig_bind = bind_md.read_bytes()
            orig_ver = ver_md.read_bytes()
            orig_ctrl = ctrl_json.read_bytes()

            tamper_cases: list[tuple[str, Path, bytes, str]] = [
                ("body", skill_md, orig_skill.replace("Проверить риски.".encode("utf-8"), "Подмена тела.".encode("utf-8")), "context.changed_card"),
                ("h1", skill_md, orig_skill.replace("# Релизный навык".encode("utf-8"), "# Подмена H1".encode("utf-8")), "context.changed_card"),
                ("link", bind_md, orig_bind.replace(sid.encode(), UUID_C.encode()), "context.changed_card"),
                ("condition", bind_md, orig_bind.replace("Когда проверяем релиз".encode("utf-8"), "Подмена условия".encode("utf-8")), "context.changed_card"),
                ("target", bind_md, orig_bind.replace(fx["ids"]["P"].encode(), fx["ids"]["Q"].encode()), "context.changed_card"),
                ("valid_until", bind_md, orig_bind.replace(b"\norder: 10\n", b'\norder: 10\nvalidUntil: "2026-06-01T00:00:00Z"\n'), "context.changed_card"),
                ("version_snapshot", ver_md, orig_ver.replace("Проверить риски.".encode("utf-8"), "Подмена снимка.".encode("utf-8")), "context.invalid_version"),
                ("control_seal", ctrl_json, orig_ctrl.replace(b'"enabled": true', b'"enabled": false'), "context.damaged"),
            ]
            for name, path, bad_bytes, expected_code in tamper_cases:
                with self.subTest(tamper=name):
                    path.write_bytes(bad_bytes)
                    try:
                        c_chk = vault_api.context_check(root)
                        codes = {row["code"] for row in c_chk["issues"]}
                        self.assertIn(expected_code, codes)
                        self.assertIn(expected_code, p_api.check(root))
                        v_chk = vault_api.check_vault(root)
                        v_codes = {row["code"] for row in v_chk["issues"]["items"]}
                        self.assertIn(expected_code, v_codes)
                        self.assertFalse(any(c.startswith("personalization.context.") for c in v_codes))
                        self.assertNotIn("state.unreadable", v_codes)
                        if expected_code in ("context.changed_card", "context.invalid_version"):
                            self.assertGreaterEqual(v_chk["sync"]["drift"], 1)
                            self.assertEqual(v_chk["sync"]["damaged"], 0)
                        else:
                            self.assertGreaterEqual(v_chk["sync"]["damaged"], 1)
                    finally:
                        orig = {skill_md: orig_skill, bind_md: orig_bind, ver_md: orig_ver, ctrl_json: orig_ctrl}[path]
                        path.write_bytes(orig)

            # Missing pair -> context.missing_pair mapped to sync.orphans
            skill_md.unlink()
            v_missing = vault_api.check_vault(root)
            self.assertIn("context.missing_pair", {r["code"] for r in v_missing["issues"]["items"]})
            self.assertGreaterEqual(v_missing["sync"]["orphans"], 1)
            skill_md.write_bytes(orig_skill)

            # Remaining CONTEXT_ISSUE_CODES: unpaired (orphans), invalid_scope (drift), incompatible (damaged)
            orphan_md = root / f"Settings/Workflows/Context/Skills/{UUID_C}.md"
            orphan_md.write_bytes(orig_skill.replace(sid.encode(), UUID_C.encode()))
            v_unpaired = vault_api.check_vault(root)
            self.assertIn("context.unpaired", {r["code"] for r in v_unpaired["issues"]["items"]})
            self.assertGreaterEqual(v_unpaired["sync"]["orphans"], 1)
            self.assertEqual(v_unpaired["sync"]["damaged"], 0)
            orphan_md.unlink()

            skill_md.write_bytes(orig_skill.replace(b"schema_version: 1", b"schema_version: 2"))
            v_incompat = vault_api.check_vault(root)
            self.assertIn("context.incompatible", {r["code"] for r in v_incompat["issues"]["items"]})
            self.assertGreaterEqual(v_incompat["sync"]["damaged"], 1)
            skill_md.write_bytes(orig_skill)

            p_rec = storage.read_record(storage.find_record(root, fx["ids"]["P"]))
            storage.edit(root, fx["ids"]["P"], p_rec["revision"], {"direction": fx["ids"]["Home"]})
            v_scope = vault_api.check_vault(root)
            self.assertIn("context.invalid_scope", {r["code"] for r in v_scope["issues"]["items"]})
            self.assertGreaterEqual(v_scope["sync"]["drift"], 1)
            self.assertEqual(v_scope["sync"]["damaged"], 0)

            # CS-14: no dead context.conflict; all 7 CONTEXT_ISSUE_CODES map cleanly without extra context.* codes
            self.assertNotIn("context.conflict", vault_check.CONFLICT_CODES)
            all_mapped = vault_check.CONFLICT_CODES | vault_check.ORPHAN_CODES | vault_check.DRIFT_CODES
            self.assertTrue({c for c in all_mapped if c.startswith("context.")} <= set(p_api.CONTEXT_ISSUE_CODES))
            self.assertEqual(
                {c: ("orphans" if c in vault_check.ORPHAN_CODES else "drift" if c in vault_check.DRIFT_CODES else "damaged")
                 for c in p_api.CONTEXT_ISSUE_CODES},
                {
                    "context.missing_pair": "orphans", "context.unpaired": "orphans",
                    "context.changed_card": "drift", "context.invalid_scope": "drift", "context.invalid_version": "drift",
                    "context.damaged": "damaged", "context.incompatible": "damaged",
                },
            )

            # Unexpected file -> context.damaged
            extra = root / "Settings/Workflows/Context/Skills/unexpected.md"
            extra.write_text("junk", encoding="utf-8")
            self.assertIn("context.damaged", {r["code"] for r in vault_api.context_check(root)["issues"]})
            extra.unlink()

    def test_symlink_hardlink_and_case_collision_rejected(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, _ = self._seed_pair(root)
            skill_md = root / f"Settings/Workflows/Context/Skills/{sid}.md"

            # Hardlink on active skill
            ext = Path(tmp) / "hardlink.md"
            os.link(skill_md, ext)
            self.assertIn("context.damaged", {r["code"] for r in vault_api.context_check(root)["issues"]})
            ext.unlink()
            self.assertEqual(vault_api.context_check(root)["status"], "ok")

            # Symlink inside Context/Skills
            sym = root / f"Settings/Workflows/Context/Skills/{UUID_C}.md"
            sym.symlink_to(skill_md)
            self.assertIn("context.damaged", {r["code"] for r in vault_api.context_check(root)["issues"]})
            sym.unlink()

            # Case collision inside Context/Skills (deterministic across APFS & POSIX)
            orig_iterdir = Path.iterdir
            skills_dir = root / "Settings/Workflows/Context/Skills"

            def _colliding_iterdir(self_path: Path):
                if self_path == skills_dir:
                    return iter([skills_dir / f"{sid}.md", skills_dir / f"{sid.upper()}.md"])
                return orig_iterdir(self_path)

            with patch.object(Path, "iterdir", _colliding_iterdir):
                self.assertIn("context.damaged", {r["code"] for r in vault_api.context_check(root)["issues"]})

    def test_p5_independence_and_personalization_check_parity(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, _ = self._seed_pair(root)

            # Context active while Glossary is uninitialized -> Glossary returns status="none" without damaged error
            self.assertEqual(p_api.glossary_lookup(root, {"terms": ["Release Gate"]})["status"], "none")
            self.assertEqual(p_api.check(root), [])

            # Initialize Glossary term and verify Glossary unaffected by Context pause
            g_rev = p_api.glossary_owner_view(root, now=FIXED_NOW)["revision"]
            p_api.glossary_owner_apply(
                root,
                {"action": "save", "term": "Release Gate", "aliases": ["РГ"], "definition": "Контрольная точка.", "scope": "vault"},
                g_rev,
                now=FIXED_NOW,
            )
            self._apply(root, {"action": "configure", "enabled": False, "proposals": False})

            g_res = p_api.glossary_lookup(root, {"terms": ["РГ"]}, now=FIXED_NOW)
            self.assertEqual(g_res["status"], "ok")
            self.assertEqual(g_res["matches"][0]["term"], "Release Gate")
            self.assertEqual(p_api.check(root), [])

            # Re-enable context, pause Glossary -> Context stays enabled, Glossary disabled
            self._apply(root, {"action": "configure", "enabled": True, "proposals": True})
            g_off = {"action": "configure", "enabled": False, "proposals": False}
            p_api.glossary_owner_apply(root, g_off, p_api.glossary_owner_view(root, now=FIXED_NOW)["revision"], now=FIXED_NOW)
            self.assertTrue(vault_api.context_owner_view(root)["enabled"])
            self.assertEqual(p_api.glossary_lookup(root, {"terms": ["РГ"]}, now=FIXED_NOW)["status"], "disabled")

            # Tamper context skill -> personalization.api.check includes context.* alongside glossary
            skill_md = root / f"Settings/Workflows/Context/Skills/{sid}.md"
            skill_md.write_bytes(skill_md.read_bytes().replace("Проверить риски.".encode("utf-8"), "Правка.".encode("utf-8")))
            self.assertIn("context.changed_card", p_api.check(root))

    def test_non_leakage_across_search_overview_catalog_ops_and_egress(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            manifest_before = catalog.manifest(root)
            search.rebuild(root)

            sid, bid = self._seed_pair(
                root,
                title=f"Скрытый {CANARY}",
                body=f"Секретная инструкция {CANARY}.",
                condition=f"Условие {CANARY}",
                target=fx["targets"]["P"],
                group=f"grp-{CANARY}",
            )
            # Also seed an agent proposal with CANARY
            with storage.write_lock(root):
                book = p_api.load_context_book(root, now=FIXED_NOW)
                chg = {"action": "save_skill", "skill": {"title": f"Прдл {CANARY}", "body": f"Тело {CANARY}"}}
                prev = p_api.context_preview_proposal(book, change=chg)
                prop = p_api.context_propose_change(book, change=chg, revision=prev["revision"], request_id=str(uuid.uuid4()))
                book.publish()
            pid = prop["proposalId"]

            self.assertEqual(catalog.manifest(root), manifest_before)
            self.assertEqual(search.search(root, CANARY), [])
            self.assertEqual(search.unified_search(root, CANARY, include_snapshots=True), [])
            search.rebuild(root)
            self.assertNotIn(CANARY.encode("utf-8"), catalog.database_path(root).read_bytes())

            overview = vault_api.Workspace(root).overview()
            self.assertNotIn(CANARY, repr(overview))
            self.assertFalse(any(storage.is_personalization_path(row["path"]) for row in overview["folders"]))

            ctx_paths = [
                f"Settings/Workflows/Context/Skills/{sid}.md",
                f"Settings/Workflows/Context/Bindings/{bid}.md",
                f"Settings/Workflows/Context/Versions/{sid}/1.md",
                f"Settings/Workflows/Context/Proposals/{pid}.md",
                f"Settings/State/preferences/context/{sid}.json",
                "Settings/State/preferences/context/control.json",
            ]
            policy_cfg = {
                "valid": True,
                "egress_mode": "opt_in",
                "opt_in_recipients": ["owner@example.com"],
                "jobs": {"briefing": {"enabled": True, "allow_external": True, "recipient": "owner@example.com"}},
                "tagged_sources": ["Settings"],
            }
            policy = ops_visibility.VaultVisibilityPolicy(root)
            for rel in ctx_paths:
                with self.subTest(rel=rel):
                    with self.assertRaises(ValueError):
                        search.read_lines(root, rel, 1, 5)
                    with self.assertRaises(ValueError):
                        search.fragment(root, rel, 1, 5)
                    self.assertTrue(ops_visibility.is_private_path(rel))
                    eg = egress_policy.evaluate_egress(root, job="briefing", sources=[rel], policy=policy_cfg)
                    self.assertFalse(eg["allowed"])
                    self.assertEqual(eg["excludedSources"][0]["reason"], "private_path")
                    self.assertEqual(eg["excludedSources"][0]["path"], "[redacted_private]")

            for kind in ("context_skill", "context_binding", "context_proposal"):
                self.assertTrue(policy.classify_operation(command="ctx", target_kind=kind, target_id=sid, entries=[]))
                redacted = policy.redact_operation({"command": "ctx", "targetKind": kind, "targetId": sid, "entries": []}, include_personal=False)
                self.assertTrue(redacted["redacted"])
                self.assertNotIn(sid, redacted["targetId"])

            # Even on tamper, check_vault never leaks CANARY or UUID stems
            skill_md = root / ctx_paths[0]
            skill_md.write_bytes(skill_md.read_bytes().replace(CANARY.encode("utf-8"), b"tampered"))
            chk_rep = vault_api.check_vault(root)
            self.assertNotIn(CANARY, repr(chk_rep))
            self.assertNotIn(sid, repr(chk_rep))

    def test_unreadable_workflows_context_and_p5_path_isolation(self) -> None:
        with TemporaryDirectory() as tmp:
            # a) Symlinked and chmod 000 Settings/Workflows/Context with absent Settings/State/preferences/
            root_sym = build_context_skills_vault(Path(tmp) / "v_sym")["root"]
            wf_dir = root_sym / "Settings/Workflows"
            wf_dir.mkdir(parents=True, exist_ok=True)
            ext_dir = Path(tmp) / "ext_ctx"
            ext_dir.mkdir()
            (wf_dir / "Context").symlink_to(ext_dir)
            self.assertFalse((root_sym / "Settings/State/preferences").exists())
            sym_chk = vault_api.check_vault(root_sym)
            self.assertEqual(sym_chk["status"], "incomplete")
            self.assertFalse(sym_chk["sync"]["complete"])
            self.assertEqual(sym_chk["sync"]["incompleteFields"], ["preferences"])
            self.assertIn("state.unreadable", {i["code"] for i in sym_chk["issues"]["items"]})

            if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() != 0:
                root_mode = build_context_skills_vault(Path(tmp) / "v_mode")["root"]
                ctx_dir = root_mode / "Settings/Workflows/Context"
                ctx_dir.mkdir(parents=True, exist_ok=True)
                ctx_dir.chmod(0o000)
                try:
                    mode_chk = vault_api.check_vault(root_mode)
                    self.assertEqual(mode_chk["status"], "incomplete")
                    self.assertFalse(mode_chk["sync"]["complete"])
                    self.assertEqual(mode_chk["sync"]["incompleteFields"], ["preferences"])
                    self.assertIn("state.unreadable", {i["code"] for i in mode_chk["issues"]["items"]})
                finally:
                    ctx_dir.chmod(0o755)

            # b) Context & Glossary isolation reject symlink or regular file at protected paths
            bad_targets = [
                ("ctx_wf_file", "Settings/Workflows/Context", "file", "context"),
                ("ctx_wf_link", "Settings/Workflows/Context", "link", "context"),
                ("ctx_pref_file", "Settings/State/preferences/context", "file", "context"),
                ("ctx_pref_link", "Settings/State/preferences/context", "link", "context"),
                ("gl_dir_file", "Settings/Glossary", "file", "glossary"),
                ("gl_dir_link", "Settings/Glossary", "link", "glossary"),
                ("gl_pref_file", "Settings/State/preferences/glossary", "file", "glossary"),
                ("gl_pref_link", "Settings/State/preferences/glossary", "link", "glossary"),
            ]
            for label, rel, kind, domain in bad_targets:
                with self.subTest(case=label):
                    v_root = build_context_skills_vault(Path(tmp) / f"iso_{label}")["root"]
                    p = v_root / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    if kind == "file":
                        p.write_text("junk", encoding="utf-8")
                    else:
                        p.symlink_to(ext_dir)
                    if domain == "context":
                        self.assertIn("context.damaged", p_api.check(v_root))
                        ctx_chk = vault_api.context_check(v_root)
                        self.assertEqual(ctx_chk["status"], "issues")
                        self.assertTrue(ctx_chk["unreadable"])
                    else:
                        book = p_api.load_glossary(v_root)
                        self.assertTrue(book.fatal)
                        self.assertIn("glossary.damaged", book.issues)
                        self.assertEqual(vault_api.glossary_lookup(v_root, {"terms": ["Термин"]})["status"], "damaged")
                        self.assertIn("glossary.damaged", p_api.check(v_root))

    def test_generation_lifecycle_state_tamper_and_multi_version_counts(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            ctrl_path = root / "Settings/State/preferences/context/control.json"

            # c) generation advances on configure, receipt-only propose, forget; unchanged on no-op configure & retry
            self._apply(root, {"action": "configure", "enabled": True, "proposals": False})
            gen0 = json.loads(ctrl_path.read_text(encoding="utf-8"))["generation"]
            self._apply(root, {"action": "configure", "enabled": True, "proposals": False})  # no-op
            self.assertEqual(json.loads(ctrl_path.read_text(encoding="utf-8"))["generation"], gen0)
            self._apply(root, {"action": "configure", "enabled": True, "proposals": True})
            gen1 = json.loads(ctrl_path.read_text(encoding="utf-8"))["generation"]
            self.assertNotEqual(gen1, gen0)

            chg = {"action": "save_skill", "skill": {"title": "Предл 1", "body": "Текст 1"}}
            req1, req2 = str(uuid.uuid4()), str(uuid.uuid4())
            with storage.write_lock(root):
                b1 = p_api.load_context_book(root, now=FIXED_NOW)
                rev1 = p_api.context_preview_proposal(b1, change=chg)["revision"]
                pid = p_api.context_propose_change(b1, change=chg, revision=rev1, request_id=req1)["proposalId"]
                b1.publish()
            gen2 = json.loads(ctrl_path.read_text(encoding="utf-8"))["generation"]
            self.assertNotEqual(gen2, gen1)
            with storage.write_lock(root):
                b2 = p_api.load_context_book(root, now=FIXED_NOW)
                p_api.context_propose_change(b2, change=chg, revision=rev1, request_id=req1)
                b2.publish()
            self.assertEqual(json.loads(ctrl_path.read_text(encoding="utf-8"))["generation"], gen2)
            with storage.write_lock(root):
                b3 = p_api.load_context_book(root, now=FIXED_NOW)
                rev2 = p_api.context_preview_proposal(b3, change=chg)["revision"]
                self.assertEqual(p_api.context_propose_change(b3, change=chg, revision=rev2, request_id=req2)["proposalId"], pid)
                b3.publish()
            gen3 = json.loads(ctrl_path.read_text(encoding="utf-8"))["generation"]
            self.assertNotEqual(gen3, gen2)
            self._apply(root, {"action": "forget", "id": pid})
            self.assertNotEqual(json.loads(ctrl_path.read_text(encoding="utf-8"))["generation"], gen3)

            # d) <id>.json tampering, members digest mismatch, missing control.json, and count==2 invalid_version
            sid1, _ = self._seed_pair(root, target=fx["targets"]["P"], title="Навык 1", group="g1")
            sid2, _ = self._seed_pair(root, target=fx["targets"]["Q"], title="Навык 2", group="g2")
            st1 = root / f"Settings/State/preferences/context/{sid1}.json"
            orig_st1, orig_ctrl = st1.read_bytes(), ctrl_path.read_bytes()

            st1.write_bytes(orig_st1.replace(b'"active"', b'"paused"'))
            self.assertIn("context.damaged", {i["code"] for i in vault_api.context_check(root)["issues"]})
            st1.write_bytes(orig_st1)

            ctrl_bad_member = json.loads(orig_ctrl)
            ctrl_bad_member["members"][sid1] = "0" * 64
            ctrl_no_seal = {k: v for k, v in ctrl_bad_member.items() if k != "seal"}
            ctrl_bad_member["seal"] = p_api.context_digest(ctrl_no_seal)
            ctrl_path.write_text(json.dumps(ctrl_bad_member), encoding="utf-8")
            self.assertIn("context.damaged", {i["code"] for i in vault_api.context_check(root)["issues"]})

            ctrl_path.unlink()
            self.assertIn("context.damaged", {i["code"] for i in vault_api.context_check(root)["issues"]})
            self.assertIn("context.damaged", p_api.check(root))
            ctrl_path.write_bytes(orig_ctrl)

            v1 = root / f"Settings/Workflows/Context/Versions/{sid1}/1.md"
            v2 = root / f"Settings/Workflows/Context/Versions/{sid2}/1.md"
            orig_v1, orig_v2 = v1.read_bytes(), v2.read_bytes()
            v1.write_bytes(orig_v1.replace("Проверить риски.".encode("utf-8"), "Испорчен 1.".encode("utf-8")))
            v2.write_bytes(orig_v2.replace("Проверить риски.".encode("utf-8"), "Испорчен 2.".encode("utf-8")))
            multi_chk = vault_api.context_check(root)
            self.assertEqual(multi_chk["counts"]["byCode"]["context.invalid_version"], 2)
            self.assertEqual(next(i for i in multi_chk["issues"] if i["code"] == "context.invalid_version")["count"], 2)
            v1.write_bytes(orig_v1)
            v2.write_bytes(orig_v2)


if __name__ == "__main__":
    unittest.main()
