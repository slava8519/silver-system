"""Wave 1 regression tests for CS-08 (reject/revoke reviewedDigest), CS-09 (clean-vault OSError rollback), and CS-37 (reconcile guards)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable
import unittest
from unittest.mock import patch
import uuid

from second_brain.core import storage
from second_brain.personalization import api as p_api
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


def _apply(root: Path, payload: dict[str, Any]) -> dict[str, Any]:
    rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
    return vault_api.context_apply_owner_action(root, payload, expected_revision=rev, now=FIXED_NOW)


def _seed_proposal(root: Path, change: dict[str, Any]) -> str:
    with storage.write_lock(root):
        book = p_api.load_context_book(root, now=FIXED_NOW)
        prev = p_api.context_preview_proposal(
            book, change=change, scope_resolver=lambda target: vault_api.context_target_chain(root, target),
        )
        out = p_api.context_propose_change(
            book, change=change, revision=prev["revision"], request_id=str(uuid.uuid4()),
            scope_resolver=lambda target: vault_api.context_target_chain(root, target),
        )
        book.publish()
    return str(out["proposalId"])


class ContextSkillsWave1Tests(unittest.TestCase):
    def test_reject_edited_proposal_and_revoke_edited_cards_cs08(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]

            prop_tamper_fns: tuple[tuple[str, Callable[[bytes], bytes]], ...] = (
                ("h1_mismatch", lambda raw: raw.replace("# Правка проп".encode("utf-8"), "# Иной H1".encode("utf-8"))),
                ("crlf", lambda raw: raw.replace(b"\n", b"\r\n")),
                ("no_trailing_lf", lambda raw: raw[:-1]),
                ("bad_frontmatter", lambda raw: raw.replace(b"\n---\n#", b"\nbroken line\n---\n#")),
            )
            for label, tamper in prop_tamper_fns:
                with self.subTest(kind="proposal", case=label):
                    pid = _seed_proposal(root, {
                        "action": "save_pair",
                        "skill": {"title": "Правка проп", "body": "Исходное тело."},
                        "binding": {"target": fx["targets"]["P"], "coverage": "self", "operations": ["analyze"], "match": "always"},
                    })
                    prop_md = root / f"Settings/Workflows/Context/Proposals/{pid}.md"
                    tampered = tamper(prop_md.read_bytes())
                    prop_md.write_bytes(tampered)
                    _apply(root, {"action": "reject", "id": pid})
                    self.assertEqual(vault_api.context_check(root)["status"], "ok")
                    self.assertEqual(vault_api.check_vault(root)["sync"]["anomalies"], 0)
                    self.assertEqual(p_api.check(root), [])

                    # Subsequent edit after reject is still caught
                    prop_md.write_bytes(tampered + b"extra\n")
                    self.assertIn("context.changed_card", {i["code"] for i in vault_api.context_check(root)["issues"]})
                    _apply(root, {"action": "forget", "id": pid})

            # Incompatible schema_version: 2 on proposal still caught even if rejected
            pid_inc = _seed_proposal(root, {
                "action": "save_skill",
                "skill": {"title": "Несовм", "body": "Тело."},
            })
            prop_inc_md = root / f"Settings/Workflows/Context/Proposals/{pid_inc}.md"
            prop_inc_md.write_bytes(prop_inc_md.read_bytes().replace(b"schema_version: 1", b"schema_version: 2"))
            _apply(root, {"action": "reject", "id": pid_inc})
            self.assertIn("context.incompatible", {i["code"] for i in vault_api.context_check(root)["issues"]})
            _apply(root, {"action": "forget", "id": pid_inc})

            # Revoke edited skill & binding (H1/link mismatch, CRLF, no trailing LF, version mismatch) -> ok until further edit
            card_cases: tuple[tuple[str, str, Callable[[bytes, str], bytes]], ...] = (
                ("skill", "h1", lambda raw, _s: raw.replace("# Навык отзыва".encode("utf-8"), "# Другой H1".encode("utf-8"))),
                ("skill", "crlf", lambda raw, _s: raw.replace(b"\n", b"\r\n")),
                ("skill", "no_lf", lambda raw, _s: raw[:-1]),
                ("skill", "version", lambda raw, _s: raw.replace(b"\nversion: 1\n", b"\nversion: 9\n")),
                ("binding", "link", lambda raw, s: raw.replace(f"Skills/{s}".encode(), f"Skills/{uuid.uuid4()}".encode())),
                ("binding", "crlf", lambda raw, _s: raw.replace(b"\n", b"\r\n")),
                ("binding", "version", lambda raw, _s: raw.replace(b"\nversion: 1\n", b"\nversion: 9\n")),
            )
            for rec_kind, label, tamper in card_cases:
                with self.subTest(kind=rec_kind, case=label):
                    res = _apply(root, {
                        "action": "save_pair",
                        "skill": {"title": "Навык отзыва", "body": "Тело."},
                        "binding": {"target": fx["targets"]["P"], "coverage": "self", "operations": ["analyze"], "match": "always"},
                    })
                    sid = next(r["id"] for r in res["affected"] if r["kind"] == "context_skill")
                    bid = next(r["id"] for r in res["affected"] if r["kind"] == "context_binding")
                    target_id = sid if rec_kind == "skill" else bid
                    folder = "Skills" if rec_kind == "skill" else "Bindings"
                    card_md = root / f"Settings/Workflows/Context/{folder}/{target_id}.md"
                    tampered = tamper(card_md.read_bytes(), sid)
                    try:
                        card_md.write_bytes(tampered)
                        _apply(root, {"action": "revoke", "id": target_id})
                        self.assertEqual(vault_api.context_check(root)["status"], "ok")
                        self.assertEqual(vault_api.check_vault(root)["sync"]["anomalies"], 0)

                        card_md.write_bytes(tampered + b"after\n")
                        self.assertIn("context.changed_card", {i["code"] for i in vault_api.context_check(root)["issues"]})
                        card_md.write_bytes(tampered.replace(b"schema_version: 1", b"schema_version: 2"))
                        self.assertIn("context.incompatible", {i["code"] for i in vault_api.context_check(root)["issues"]})
                    finally:
                        _apply(root, {"action": "forget", "id": sid})

    def test_first_publication_fault_injection_prunes_empty_dirs_cs09(self) -> None:
        real_replace = storage.replace_bytes
        q_p = {"target": None, "operation": "analyze", "audience": "owner", "purpose": "owner"}

        for mode in ("save_pair", "propose"):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp, patch(
                "second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)
            ):
                fx = build_context_skills_vault(Path(tmp) / "vault")
                root = fx["root"]
                query = {**q_p, "target": fx["targets"]["P"]}
                pair_chg = {
                    "action": "save_pair",
                    "skill": {"title": "Первый", "body": "Тело первого."},
                    "binding": {"target": fx["targets"]["P"], "coverage": "self", "operations": ["analyze"], "match": "always"},
                }

                step = 1
                while True:
                    calls = 0

                    def _fail_on_step(target: Path, old: bytes | None, new: bytes, _limit: int = step) -> None:
                        nonlocal calls
                        calls += 1
                        if calls == _limit:
                            raise OSError(f"simulated crash at step {_limit}")
                        real_replace(target, old, new)

                    succeeded = False
                    with patch.object(storage, "replace_bytes", _fail_on_step):
                        try:
                            if mode == "save_pair":
                                _apply(root, pair_chg)
                            else:
                                prev = vault_api.context_preview(root, {"audience": "owner", "change": pair_chg}, now=FIXED_NOW)
                                vault_api.context_propose(
                                    root, {"audience": "owner", "change": pair_chg, "revision": prev["revision"], "requestId": str(uuid.uuid4())},
                                    now=FIXED_NOW,
                                )
                            succeeded = True
                        except OSError:
                            pass
                    if succeeded:
                        self.assertGreaterEqual(step, 3)
                        break

                    self.assertFalse(storage.tx_journal(root).exists())
                    self.assertFalse((root / "Settings/Workflows/Context").exists())
                    self.assertFalse((root / "Settings/State/preferences/context").exists())
                    self.assertEqual(vault_api.context_candidates(root, query, now=FIXED_NOW)["status"], "none")
                    self.assertEqual(vault_api.context_preview(root, {"audience": "owner", "change": pair_chg}, now=FIXED_NOW)["status"], "preview")
                    self.assertEqual(vault_api.context_check(root)["status"], "ok")
                    self.assertEqual(vault_api.check_vault(root)["sync"]["anomalies"], 0)
                    step += 1

        # Empty safe Context/* dirs (no control.json, zero visible files) stay ok/none; stray <uuid>.json without control.json -> damaged
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            for rel in (
                "Settings/Workflows/Context/Skills",
                "Settings/Workflows/Context/Bindings",
                "Settings/Workflows/Context/Versions",
                "Settings/Workflows/Context/Proposals",
                "Settings/State/preferences/context",
            ):
                (root / rel).mkdir(parents=True, exist_ok=True)
            query = {"target": fx["targets"]["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}
            self.assertEqual(vault_api.context_candidates(root, query, now=FIXED_NOW)["status"], "none")
            self.assertEqual(vault_api.context_check(root)["status"], "ok")
            self.assertEqual(
                vault_api.context_preview(root, {"audience": "owner", "change": {"action": "save_skill", "skill": {"title": "А", "body": "Б"}}}, now=FIXED_NOW)["status"],
                "preview",
            )
            (root / f"Settings/State/preferences/context/{uuid.uuid4()}.json").write_text("{}", encoding="utf-8")
            self.assertEqual(vault_api.context_candidates(root, query, now=FIXED_NOW)["status"], "damaged")
            with self.assertRaisesRegex(ValueError, "damaged"):
                vault_api.context_preview(
                    root, {"audience": "owner", "change": {"action": "save_skill", "skill": {"title": "А", "body": "Б"}}}, now=FIXED_NOW,
                )

    def test_reconcile_rejects_h1_link_mismatch_and_clean_records_cs37(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            res = _apply(root, {
                "action": "save_pair",
                "skill": {"title": "Заголовок H1", "body": "Текст."},
                "binding": {"target": fx["targets"]["P"], "coverage": "self", "operations": ["analyze"], "match": "always"},
            })
            sid = next(r["id"] for r in res["affected"] if r["kind"] == "context_skill")
            bid = next(r["id"] for r in res["affected"] if r["kind"] == "context_binding")

            # Clean active records reject reconcile in any mode with invalid_transition
            for rec_id, modes in ((sid, ("accept_edit", "return_approved")), (bid, ("accept_edit", "return_approved", "confirm_scope"))):
                for mode in modes:
                    with self.subTest(clean=rec_id, mode=mode), self.assertRaisesRegex(ValueError, "invalid_transition"):
                        _apply(root, {"action": "reconcile", "id": rec_id, "mode": mode})
                self.assertEqual(vault_api.context_owner_detail(root, rec_id, now=FIXED_NOW)["version"], 1)

            # h1_mismatch on skill -> invalid_fields (version unchanged)
            skill_md = root / f"Settings/Workflows/Context/Skills/{sid}.md"
            skill_md.write_bytes(skill_md.read_bytes().replace("# Заголовок H1".encode("utf-8"), "# Иной H1".encode("utf-8")))
            with self.assertRaisesRegex(ValueError, "invalid_fields"):
                _apply(root, {"action": "reconcile", "id": sid, "mode": "accept_edit"})
            self.assertEqual(vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["version"], 1)

            # link_mismatch on binding -> invalid_fields (version unchanged)
            bind_md = root / f"Settings/Workflows/Context/Bindings/{bid}.md"
            bind_md.write_bytes(bind_md.read_bytes().replace(f"Skills/{sid}".encode(), f"Skills/{uuid.uuid4()}".encode()))
            with self.assertRaisesRegex(ValueError, "invalid_fields"):
                _apply(root, {"action": "reconcile", "id": bid, "mode": "accept_edit"})
            self.assertEqual(vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["version"], 1)


if __name__ == "__main__":
    unittest.main()
