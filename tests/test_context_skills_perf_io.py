"""Wave 2 regression, sys.addaudithook I/O, and performance tests (CS-11, CS-12, CS-32, CS-33, CS-38, CS-40)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from typing import Any
import unittest
from unittest.mock import patch
import uuid

from second_brain.core import storage
from second_brain.people import api as people_api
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


class _AuditTracker:
    """Process-safe scoped audit hook collector (no filesystem calls inside hook callback)."""

    _active: _AuditTracker | None = None
    _installed: bool = False

    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []
        self._last_io_open: str | None = None

    @classmethod
    def _hook(cls, event: str, args: tuple[Any, ...]) -> None:
        inst = cls._active
        if inst is None or event not in ("open", "os.scandir", "os.listdir") or not args:
            return
        raw = args[0]
        if isinstance(raw, (str, bytes, os.PathLike)):
            decoded = os.fsdecode(raw)
            if event == "open":
                mode = args[1] if len(args) >= 2 else None
                if mode is None and inst._last_io_open == decoded:
                    inst._last_io_open = None
                    return
                inst._last_io_open = decoded if mode is not None else None
            inst.events.append((event, decoded))

    def __enter__(self) -> _AuditTracker:
        if not _AuditTracker._installed:
            sys.addaudithook(_AuditTracker._hook)
            _AuditTracker._installed = True
        _AuditTracker._active = self
        return self

    def __exit__(self, *_exc: object) -> None:
        _AuditTracker._active = None

    def rel_events(self, root: Path, event: str) -> list[str]:
        root_res = root.resolve()
        out: list[str] = []
        for ev, raw_path in self.events:
            if ev != event:
                continue
            try:
                rel = Path(raw_path).resolve().relative_to(root_res).as_posix()
            except (OSError, ValueError):
                continue
            out.append(rel)
        return out


def _dump_json(data: dict[str, Any]) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _seed_bulk_context_vault(
    root: Path,
    *,
    n_pairs: int,
    matching_target: dict[str, Any],
    other_targets: list[dict[str, Any]],
    n_matching: int = 5,
    n_proposals: int = 0,
    enabled: bool = True,
) -> tuple[list[str], list[str]]:
    """Materialize a valid v2 multi-version context vault quickly via public serialization APIs."""
    wf = root / "Settings/Workflows/Context"
    st = root / "Settings/State/preferences/context"
    for sub in ("Skills", "Bindings", "Versions", "Proposals"):
        (wf / sub).mkdir(parents=True, exist_ok=True)
    st.mkdir(parents=True, exist_ok=True)

    fp_cache: dict[str, str] = {}
    for tgt in [matching_target, *other_targets]:
        key = json.dumps(tgt, sort_keys=True)
        if key not in fp_cache:
            fp_cache[key] = str(vault_api.context_target_chain(root, tgt)["scopeFingerprint"])

    members: dict[str, str] = {}
    match_sids: list[str] = []
    match_bids: list[str] = []

    def _write_member(rec_id: str, state: dict[str, Any]) -> None:
        raw_st = _dump_json(state)
        (st / f"{rec_id}.json").write_bytes(raw_st)
        members[rec_id] = p_api.context_digest(raw_st)

    for idx in range(n_pairs):
        sid = str(uuid.uuid4())
        bid = str(uuid.uuid4())
        tgt = matching_target if idx < n_matching else other_targets[idx % len(other_targets)]
        tgt_fp = fp_cache[json.dumps(tgt, sort_keys=True)]
        if idx < n_matching:
            match_sids.append(sid)
            match_bids.append(bid)

        sk_v1 = p_api.serialize_context_card({"type": "context_skill", "schema_version": 1, "id": sid, "version": 1, "title": f"Навык {idx}", "body": f"Черновик {idx}."})
        sk_v2 = p_api.serialize_context_card({"type": "context_skill", "schema_version": 1, "id": sid, "version": 2, "title": f"Навык {idx}", "body": f"Актуально {idx}."})
        (wf / f"Skills/{sid}.md").write_bytes(sk_v2)
        (wf / f"Versions/{sid}").mkdir(parents=True, exist_ok=True)
        (wf / f"Versions/{sid}/1.md").write_bytes(sk_v1)
        (wf / f"Versions/{sid}/2.md").write_bytes(sk_v2)
        sk_d1, sk_d2 = p_api.context_digest(sk_v1), p_api.context_digest(sk_v2)
        _write_member(sid, {
            "schema_version": 1, "kind": "context_skill", "id": sid, "status": "active", "origin": "owner_entry",
            "version": 2, "digest": sk_d2, "approvedDigest": sk_d2, "approvedAt": FIXED_NOW, "approvedVia": "owner_web",
            "createdAt": FIXED_NOW, "versions": [{"version": 1, "digest": sk_d1}, {"version": 2, "digest": sk_d2}],
            "events": [{"action": "save_skill", "at": FIXED_NOW, "channel": "owner_web", "version": 2}],
        })

        bd_v1 = p_api.serialize_context_card({
            "type": "context_binding", "schema_version": 1, "id": bid, "version": 1, "skillId": sid,
            "target": tgt, "coverage": "self", "operations": ["analyze"], "purpose": "owner", "match": "always", "order": (100 + idx) % 1000,
        })
        bd_v2 = p_api.serialize_context_card({
            "type": "context_binding", "schema_version": 1, "id": bid, "version": 2, "skillId": sid,
            "target": tgt, "coverage": "self", "operations": ["analyze"], "purpose": "owner", "match": "always", "order": idx % 1000,
        })
        (wf / f"Bindings/{bid}.md").write_bytes(bd_v2)
        (wf / f"Versions/{bid}").mkdir(parents=True, exist_ok=True)
        (wf / f"Versions/{bid}/1.md").write_bytes(bd_v1)
        (wf / f"Versions/{bid}/2.md").write_bytes(bd_v2)
        bd_d1, bd_d2 = p_api.context_digest(bd_v1), p_api.context_digest(bd_v2)
        _write_member(bid, {
            "schema_version": 1, "kind": "context_binding", "id": bid, "status": "active", "origin": "owner_entry",
            "version": 2, "digest": bd_d2, "approvedDigest": bd_d2, "approvedAt": FIXED_NOW, "approvedVia": "owner_web",
            "createdAt": FIXED_NOW, "scopeFingerprint": tgt_fp, "brokenScope": False,
            "versions": [{"version": 1, "digest": bd_d1}, {"version": 2, "digest": bd_d2}],
            "events": [{"action": "save_binding", "at": FIXED_NOW, "channel": "owner_web", "version": 2}],
        })

    for pid_idx in range(n_proposals):
        pid = str(uuid.uuid4())
        chg = {"action": "save_skill", "skill": {"title": f"Предложение {pid_idx}", "body": f"Текст {pid_idx}."}}
        p_raw = p_api.serialize_context_card({"type": "context_proposal", "schema_version": 1, "id": pid, "change": chg})
        (wf / f"Proposals/{pid}.md").write_bytes(p_raw)
        p_dig = p_api.context_digest(p_raw)
        _write_member(pid, {
            "schema_version": 1, "kind": "context_proposal", "id": pid, "status": "accepted", "origin": "agent_proposal",
            "digest": p_dig, "evidenceFingerprint": "0" * 64, "createdAt": FIXED_NOW,
            "events": [{"action": "accept", "at": FIXED_NOW, "channel": "owner_web"}],
        })

    ctrl: dict[str, Any] = {
        "schema_version": 1, "enabled": enabled, "proposals": True, "generation": str(uuid.uuid4()),
        "members": members, "receipts": {}, "gone": {},
    }
    ctrl["seal"] = p_api.context_digest(ctrl)
    (st / "control.json").write_bytes(_dump_json(ctrl))
    return match_sids, match_bids


class ContextSkillsPerfIoTests(unittest.TestCase):
    def test_people_lookup_header_only_and_broken_card_isolation_cs38(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, ids, targets = fx["root"], fx["ids"], fx["targets"]
            person_md = next(p for p in (root / "People").glob("*.md") if ids["person_a"] in p.read_text(encoding="utf-8"))
            obs_marker = "OBS_CANARY_CS38_7712"
            person_md.write_text(
                person_md.read_text(encoding="utf-8") + f"\n## Личные наблюдения\n\n- 2026-05-01: {obs_marker}\n" + ("z" * 32768) + "\n",
                encoding="utf-8",
            )
            (root / "People/Malformed.md").write_text("---\nbad: [unclosed\n---\n", encoding="utf-8")

            rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            vault_api.context_apply_owner_action(root, {
                "action": "save_pair", "skill": {"title": "Для проекта", "body": "Шаг 1."},
                "binding": {"target": targets["P"], "coverage": "self", "operations": ["analyze"], "match": "always"},
            }, expected_revision=rev, now=FIXED_NOW)

            real_parse = storage.parse_record
            real_read_version = storage.read_version
            seen_data: list[bytes] = []

            def _guard_parse(path: Path, data: bytes, *args: object, **kwargs: object) -> object:
                seen_data.append(data)
                self.assertNotIn(obs_marker.encode("utf-8"), data)
                return real_parse(path, data, *args, **kwargs)  # type: ignore[arg-type]

            def _guard_read_version(path: Path, *args: object, **kwargs: object) -> bytes:
                if (root / "People").resolve() in Path(path).resolve().parents:
                    raise AssertionError(f"read_version must not read non-pending {path}")
                return real_read_version(path, *args, **kwargs)  # type: ignore[arg-type]

            with (
                patch.object(storage, "parse_record", side_effect=_guard_parse),
                patch.object(storage, "read_version", side_effect=_guard_read_version),
                _AuditTracker() as tracker,
            ):
                p_ref = people_api.resolve_context_target(root, "person", ids["person_a"])
                self.assertEqual((p_ref or {}).get("id"), ids["person_a"])
                cand = vault_api.context_candidates(root, {"target": targets["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}, now=FIXED_NOW)
                self.assertEqual(cand["status"], "ok")
            self.assertTrue(seen_data)
            self.assertTrue(any(p.startswith("People/") for p in tracker.rel_events(root, "open")))

    def test_disabled_control_status_is_o1_zero_scandir_cs33(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            _seed_bulk_context_vault(
                root, n_pairs=200, matching_target=fx["targets"]["P"],
                other_targets=[fx["targets"]["Home"], fx["targets"]["Perf"]], enabled=False,
            )
            q_p = {"target": fx["targets"]["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}
            with _AuditTracker() as tracker:
                ctrl = p_api.read_context_control_status(root, use_lock=False)
                cand = vault_api.context_candidates(root, q_p, now=FIXED_NOW)
            self.assertFalse(ctrl["enabled"])
            self.assertEqual(cand["status"], "disabled")
            opened = tracker.rel_events(root, "open")
            self.assertFalse(any(p.startswith("Settings/Workflows/Context/") for p in opened), opened)
            state_opens = [p for p in opened if p.startswith("Settings/State/preferences/context/")]
            self.assertEqual(set(state_opens), {"Settings/State/preferences/context/control.json"})
            scanned = tracker.rel_events(root, "os.scandir") + tracker.rel_events(root, "os.listdir")
            self.assertFalse(any("Settings/State/preferences/context" in s or "Settings/Workflows/Context" in s for s in scanned), scanned)

    def test_candidates_and_resolve_lazy_io_and_single_scan_cs11_cs32(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            match_sids, _ = _seed_bulk_context_vault(
                root, n_pairs=100, matching_target=fx["targets"]["P"],
                other_targets=[fx["targets"]["Home"], fx["targets"]["Perf"]], n_matching=4, n_proposals=15,
            )
            self.assertEqual(vault_api.context_check(root)["status"], "ok")
            q_p = {"target": fx["targets"]["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}

            with _AuditTracker() as tr_cand:
                cand = vault_api.context_candidates(root, q_p, now=FIXED_NOW)
            self.assertEqual((cand["status"], cand["total"]), ("ok", 4))
            cand_opens = tr_cand.rel_events(root, "open")
            self.assertEqual([p for p in cand_opens if p.startswith("Settings/Workflows/Context/Proposals/")], [])
            self.assertEqual([p for p in cand_opens if p.startswith("Settings/Workflows/Context/Versions/")], [])
            skill_opens = [p for p in cand_opens if p.startswith("Settings/Workflows/Context/Skills/")]
            self.assertEqual(set(skill_opens), {f"Settings/Workflows/Context/Skills/{sid}.md" for sid in match_sids})
            people_scans = [s for s in tr_cand.rel_events(root, "os.scandir") + tr_cand.rel_events(root, "os.listdir") if s == "People"]
            self.assertLessEqual(len(people_scans), 1)

            with _AuditTracker() as tr_res:
                res = vault_api.context_resolve(root, {**q_p, "revision": cand["revision"], "votes": {}}, now=FIXED_NOW)
            self.assertEqual((res["status"], len(res["selected"])), ("ok", 4))
            res_opens = tr_res.rel_events(root, "open")
            self.assertEqual([p for p in res_opens if p.startswith("Settings/Workflows/Context/Proposals/")], [])
            self.assertFalse(any(p.endswith("/1.md") for p in res_opens if p.startswith("Settings/Workflows/Context/Versions/")), res_opens)

            with _AuditTracker() as tr_vault:
                v_cand = vault_api.context_candidates(root, {"target": {"kind": "vault"}, "operation": "analyze", "audience": "owner", "purpose": "owner"}, now=FIXED_NOW)
            self.assertEqual(v_cand["status"], "none")
            self.assertEqual([p for p in tr_vault.rel_events(root, "open") if p.startswith("People/")], [])

            # Fast selection loader still catches tampered state JSON, stray Skills/*.json, and non-subdir in Versions/
            st_skill = root / f"Settings/State/preferences/context/{match_sids[0]}.json"
            orig_st = st_skill.read_bytes()
            st_skill.write_bytes(orig_st.replace(b'"active"', b'"paused"'))
            self.assertEqual(vault_api.context_candidates(root, q_p, now=FIXED_NOW)["status"], "damaged")
            st_skill.write_bytes(orig_st)

            for stray in (
                root / "Settings/Workflows/Context/Skills/stray.json",
                root / "Settings/Workflows/Context/Versions/stray.txt",
            ):
                stray.write_text("junk", encoding="utf-8")
                try:
                    self.assertEqual(vault_api.context_candidates(root, q_p, now=FIXED_NOW)["status"], "damaged")
                finally:
                    stray.unlink()

    def test_fast_selection_integrity_regressions_cs32(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            match_sids, match_bids = _seed_bulk_context_vault(
                root, n_pairs=10, matching_target=fx["targets"]["P"],
                other_targets=[fx["targets"]["Home"], fx["targets"]["Perf"]], n_matching=2,
            )
            q_p = {"target": fx["targets"]["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}
            unrelated_sid = next(
                p.stem for p in sorted((root / "Settings/Workflows/Context/Skills").glob("*.md"))
                if p.stem not in match_sids
            )

            # 1. Corrupting an unrelated Home skill's state JSON -> status == "damaged"
            unrel_st = root / f"Settings/State/preferences/context/{unrelated_sid}.json"
            orig_unrel_st = unrel_st.read_bytes()
            for bad_bytes in (b"{corrupt", orig_unrel_st.replace(b'"active"', b'"paused"')):
                unrel_st.write_bytes(bad_bytes)
                try:
                    self.assertEqual(vault_api.context_candidates(root, q_p, now=FIXED_NOW)["status"], "damaged")
                finally:
                    unrel_st.write_bytes(orig_unrel_st)

            # 2. Deleting historical Versions/<matching_bid>/1.md on an intact matching binding -> status == "needs_review"
            ver1 = root / f"Settings/Workflows/Context/Versions/{match_bids[0]}/1.md"
            orig_ver1 = ver1.read_bytes()
            ver1.unlink()
            try:
                self.assertEqual(vault_api.context_candidates(root, q_p, now=FIXED_NOW)["status"], "needs_review")
            finally:
                ver1.write_bytes(orig_ver1)

            # 3. Symlink inside Versions/<unrelated_sid>/evil.md -> status == "damaged"
            evil_target = Path(tmp) / "outside.md"
            evil_target.write_text("outside", encoding="utf-8")
            evil_link = root / f"Settings/Workflows/Context/Versions/{unrelated_sid}/evil.md"
            evil_link.symlink_to(evil_target)
            try:
                self.assertEqual(vault_api.context_candidates(root, q_p, now=FIXED_NOW)["status"], "damaged")
            finally:
                evil_link.unlink()

    def test_check_vault_single_pass_and_unreadable_parity_cs12(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            _seed_bulk_context_vault(
                root, n_pairs=20, matching_target=fx["targets"]["P"],
                other_targets=[fx["targets"]["Home"], fx["targets"]["Perf"]], n_matching=2,
            )
            with _AuditTracker() as tracker:
                res = vault_api.check_vault(root)
            self.assertEqual(res["sync"]["anomalies"], 0)
            scans = tracker.rel_events(root, "os.scandir") + tracker.rel_events(root, "os.listdir")
            for ctx_dir in ("Settings/Workflows/Context", "Settings/Workflows/Context/Skills", "Settings/State/preferences/context"):
                self.assertLessEqual(scans.count(ctx_dir), 1, (ctx_dir, scans))
            opened = tracker.rel_events(root, "open")
            skill_files = [p for p in opened if p.startswith("Settings/Workflows/Context/Skills/")]
            self.assertEqual(len(skill_files), len(set(skill_files)))

            # state.unreadable parity when Context is chmod 000 or symlinked
            if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() != 0:
                ctx_dir_p = root / "Settings/Workflows/Context"
                ctx_dir_p.chmod(0o000)
                try:
                    bad = vault_api.check_vault(root)
                    self.assertEqual((bad["status"], bad["sync"]["complete"]), ("incomplete", False))
                    self.assertIn("state.unreadable", {i["code"] for i in bad["issues"]["items"]})
                finally:
                    ctx_dir_p.chmod(0o755)
            sym_root = build_context_skills_vault(Path(tmp) / "sym_vault")["root"]
            (sym_root / "Settings/Workflows").mkdir(parents=True, exist_ok=True)
            ext_dir = Path(tmp) / "ext_ctx"
            ext_dir.mkdir()
            (sym_root / "Settings/Workflows/Context").symlink_to(ext_dir)
            bad_sym = vault_api.check_vault(sym_root)
            self.assertEqual((bad_sym["status"], bad_sym["sync"]["complete"]), ("incomplete", False))
            self.assertIn("state.unreadable", {i["code"] for i in bad_sym["issues"]["items"]})

    def test_owner_view_linear_binding_counts_cs40(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            _seed_bulk_context_vault(
                root, n_pairs=500, matching_target=fx["targets"]["P"],
                other_targets=[fx["targets"]["Home"], fx["targets"]["Perf"]], n_matching=5,
            )
            with storage.vault_lock(root, write=False):
                book = p_api.load_context_book(root, now=FIXED_NOW, require_scopes=False, use_lock=False)
                t0 = time.perf_counter()
                view = p_api.context_owner_view_data(book, limit=20)
                elapsed = time.perf_counter() - t0
            self.assertEqual(view["total"], 1000)
            self.assertLess(elapsed, 0.2, f"context_owner_view_data took {elapsed:.3f}s")


if __name__ == "__main__":
    unittest.main()
