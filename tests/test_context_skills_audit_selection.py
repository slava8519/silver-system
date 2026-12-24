"""Audit remediation selection & perf-invariant regression tests (D10, zero Versions/ reads)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from typing import Any, Mapping
import unittest
from unittest.mock import patch
import uuid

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


class _OpenTracker:
    _active: _OpenTracker | None = None
    _installed: bool = False

    def __init__(self) -> None:
        self.opens: list[str] = []
        self._last_io_open: str | None = None

    @classmethod
    def _hook(cls, event: str, args: tuple[Any, ...]) -> None:
        inst = cls._active
        if inst is None or event != "open" or not args:
            return
        raw = args[0]
        if isinstance(raw, (str, bytes, os.PathLike)):
            decoded = os.fsdecode(raw)
            mode = args[1] if len(args) >= 2 else None
            if mode is None and inst._last_io_open == decoded:
                inst._last_io_open = None
                return
            inst._last_io_open = decoded if mode is not None else None
            inst.opens.append(decoded)

    def __enter__(self) -> _OpenTracker:
        if not _OpenTracker._installed:
            sys.addaudithook(_OpenTracker._hook)
            _OpenTracker._installed = True
        _OpenTracker._active = self
        return self

    def __exit__(self, *_exc: object) -> None:
        _OpenTracker._active = None

    def rel_opens(self, root: Path) -> list[str]:
        root_res = root.resolve()
        out: list[str] = []
        for raw_path in self.opens:
            try:
                out.append(Path(raw_path).resolve().relative_to(root_res).as_posix())
            except (OSError, ValueError):
                continue
        return out


def _apply(root: Path, payload: Mapping[str, Any]) -> dict[str, Any]:
    rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
    return vault_api.context_owner_apply(root, dict(payload), rev, now=FIXED_NOW)


def _seed_pair(
    root: Path,
    target: Mapping[str, Any],
    label: str,
    *,
    coverage: str = "subtree",
    operations: list[str] | None = None,
) -> tuple[str, str]:
    sid, bid = str(uuid.uuid4()), str(uuid.uuid4())
    rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
    vault_api.context_owner_apply(
        root,
        {
            "action": "save_pair",
            "skill": {"title": f"Метод {label}", "body": f"Сверь основание {label}"},
            "binding": {
                "target": dict(target),
                "coverage": coverage,
                "operations": operations or ["analyze"],
                "purpose": "owner",
                "match": "always",
                "order": 100,
            },
        },
        rev,
        reserved_ids={"skillId": sid, "bindingId": bid},
        now=FIXED_NOW,
    )
    return sid, bid


def _q(target: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    return {"target": dict(target), "operation": "analyze", "audience": "owner", "purpose": "owner", **extra}


class ContextSkillsAuditSelectionTests(unittest.TestCase):
    def test_d10_missing_binding_card_isolates_unrelated_scopes_and_fails_closed_on_missing_snapshot(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, targets = fx["root"], fx["targets"]
            si, bi = _seed_pair(root, targets["IT"], "it")
            sp, bp = _seed_pair(root, targets["Perf"], "perf")

            before_perf = vault_api.context_candidates(root, _q(targets["Perf"]), now=FIXED_NOW)
            self.assertEqual([c["skillId"] for c in before_perf["candidates"]], [sp])

            bind_path = root / f"Settings/Workflows/Context/Bindings/{bi}.md"
            orig_bytes = bind_path.read_bytes()
            bind_path.unlink()

            # Own scope (matching IT chain + op) -> needs_review
            cand_it = vault_api.context_candidates(root, _q(targets["IT"]), now=FIXED_NOW)
            self.assertEqual((cand_it["status"], cand_it["candidates"]), ("needs_review", []))
            cand_p = vault_api.context_candidates(root, _q(targets["P"]), now=FIXED_NOW)
            self.assertEqual((cand_p["status"], cand_p["candidates"]), ("needs_review", []))

            # Unrelated scopes, skipped skill, unrelated operation, and prior verify on Perf -> isolated!
            cand_perf = vault_api.context_candidates(root, _q(targets["Perf"]), now=FIXED_NOW)
            self.assertEqual(cand_perf["status"], "ok")
            self.assertEqual([c["skillId"] for c in cand_perf["candidates"]], [sp])
            res_perf = vault_api.context_resolve(root, {**_q(targets["Perf"]), "revision": cand_perf["revision"], "votes": {}}, now=FIXED_NOW)
            self.assertEqual((res_perf["status"], [s["bindingId"] for s in res_perf["selected"]]), ("ok", [bp]))
            ver_perf = vault_api.context_verify(root, {**_q(targets["Perf"]), "revision": before_perf["revision"], "votes": {}}, now=FIXED_NOW)
            self.assertEqual(ver_perf["status"], "ok")

            self.assertEqual(vault_api.context_candidates(root, _q(targets["Home"]), now=FIXED_NOW)["status"], "none")
            self.assertEqual(vault_api.context_candidates(root, _q(targets["IT"], skipSkillIds=[si]), now=FIXED_NOW)["status"], "none")
            self.assertEqual(vault_api.context_candidates(root, _q(targets["IT"], operation="answer"), now=FIXED_NOW)["status"], "none")

            # Missing snapshot alongside missing working card -> global fail-closed needs_review
            ver_path = root / f"Settings/Workflows/Context/Versions/{bi}/1.md"
            orig_ver = ver_path.read_bytes()
            ver_path.unlink()
            self.assertEqual(vault_api.context_candidates(root, _q(targets["Perf"]), now=FIXED_NOW)["status"], "needs_review")
            self.assertEqual(vault_api.context_candidates(root, _q(targets["Home"]), now=FIXED_NOW)["status"], "needs_review")
            ver_path.write_bytes(orig_ver)

            # Corrupt snapshot -> global fail-closed needs_review
            ver_path.write_bytes(orig_ver.replace(b"order: 100", b"order: 999"))
            self.assertEqual(vault_api.context_candidates(root, _q(targets["Perf"]), now=FIXED_NOW)["status"], "needs_review")
            ver_path.write_bytes(orig_ver)

            # Restoring working file recovers IT cleanly
            bind_path.write_bytes(orig_bytes)
            self.assertEqual(vault_api.context_candidates(root, _q(targets["IT"]), now=FIXED_NOW)["status"], "ok")

    def test_d10_broken_scope_missing_skill_and_missing_old_version_preserve_isolation(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, targets = fx["root"], fx["targets"]
            si, bi = _seed_pair(root, targets["IT"], "it")
            sp, _ = _seed_pair(root, targets["Perf"], "perf")

            # Create v2 on bi, then delete historical v1 snapshot -> IT needs_review, Perf stays ok
            _apply(root, {
                "action": "save_binding",
                "binding": {
                    "id": bi, "skillId": si, "target": targets["IT"],
                    "coverage": "subtree", "operations": ["analyze"], "purpose": "owner", "match": "always", "order": 77,
                },
            })
            v1_path = root / f"Settings/Workflows/Context/Versions/{bi}/1.md"
            orig_v1 = v1_path.read_bytes()
            v1_path.unlink()
            self.assertEqual(vault_api.context_candidates(root, _q(targets["IT"]), now=FIXED_NOW)["status"], "needs_review")
            perf_c = vault_api.context_candidates(root, _q(targets["Perf"]), now=FIXED_NOW)
            self.assertEqual((perf_c["status"], [c["skillId"] for c in perf_c["candidates"]]), ("ok", [sp]))
            v1_path.write_bytes(orig_v1)

            # Missing Skills/<si>.md -> IT needs_review, Perf stays ok
            sk_path = root / f"Settings/Workflows/Context/Skills/{si}.md"
            orig_sk = sk_path.read_bytes()
            sk_path.unlink()
            self.assertEqual(vault_api.context_candidates(root, _q(targets["IT"]), now=FIXED_NOW)["status"], "needs_review")
            self.assertEqual(vault_api.context_candidates(root, _q(targets["Perf"]), now=FIXED_NOW)["status"], "ok")
            sk_path.write_bytes(orig_sk)

    def test_healthy_selection_hot_path_zero_versions_reads(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, targets = fx["root"], fx["targets"]
            _seed_pair(root, targets["IT"], "it")
            sp, bp = _seed_pair(root, targets["Perf"], "perf")
            for idx in range(12):
                _seed_pair(root, targets["Home"], f"home-{idx}")

            with _OpenTracker() as tr_cand:
                cand = vault_api.context_candidates(root, _q(targets["Perf"]), now=FIXED_NOW)
            self.assertEqual((cand["status"], len(cand["candidates"])), ("ok", 1))
            cand_opens = tr_cand.rel_opens(root)
            self.assertEqual([p for p in cand_opens if p.startswith("Settings/Workflows/Context/Versions/")], [])
            self.assertEqual([p for p in cand_opens if p.startswith("Settings/Workflows/Context/Proposals/")], [])
            self.assertEqual(
                {p for p in cand_opens if p.startswith("Settings/Workflows/Context/Skills/")},
                {f"Settings/Workflows/Context/Skills/{sp}.md"},
            )

            with _OpenTracker() as tr_res:
                res = vault_api.context_resolve(root, {**_q(targets["Perf"]), "revision": cand["revision"], "votes": {}}, now=FIXED_NOW)
            self.assertEqual((res["status"], len(res["selected"])), ("ok", 1))
            res_opens = tr_res.rel_opens(root)
            self.assertEqual(
                {p for p in res_opens if p.startswith("Settings/Workflows/Context/Versions/")},
                {f"Settings/Workflows/Context/Versions/{bp}/1.md", f"Settings/Workflows/Context/Versions/{sp}/1.md"},
            )

            # Direct approved_snapshot_card on healthy lazy book performs zero Versions/ opens
            book = p_api.load_context_book(root, now=FIXED_NOW, fast=True)
            with _OpenTracker() as tr_snap:
                card = p_api.approved_snapshot_card(book, book.items[bp])
            self.assertIsNotNone(card)
            self.assertEqual(card["id"], bp)  # type: ignore[index]
            self.assertEqual(tr_snap.rel_opens(root), [])
            _ = json.dumps(cand, ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()
