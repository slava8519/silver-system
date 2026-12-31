"""CS3.C black-box CLI, pagination, budgets, input validation & mode-independence tests (A01, A02, A11, A13)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Any, Mapping
import unittest
from unittest.mock import patch
import uuid

from second_brain.core import storage
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.personalization import api as p_api
from second_brain.search import api as search_api
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli
    from .context_skills_fixture import BINDING_UUIDS, FIXED_NOW, SKILL_UUIDS, build_context_skills_vault
else:
    from cli_test_helpers import run_cli
    from context_skills_fixture import BINDING_UUIDS, FIXED_NOW, SKILL_UUIDS, build_context_skills_vault

CASES_PATH = Path(__file__).resolve().parents[1] / "docs/context-skills-cases.json"
CANARY_TITLE = "CanaryCtxTitle991"
CANARY_BODY = "CanaryCtxBodySecret992"
CANARY_COND = "CanaryCtxCond993"
CANARY_GROUP = "canaryctxgrp994"


def _fixed_clock(moment_utc: str) -> type[datetime]:
    moment = datetime.strptime(moment_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> _Clock:
            dt = moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)
            return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)

    return _Clock


def _apply(
    root: Path,
    payload: Mapping[str, Any],
    *,
    reserved_ids: Mapping[str, str] | None = None,
    now: str = FIXED_NOW,
) -> dict[str, Any]:
    rev = vault_api.context_owner_view(root, now=now)["revision"]
    return vault_api.context_owner_apply(root, payload, rev, reserved_ids=reserved_ids, now=now)


def _seed_skill(root: Path, *, title: str, body: str, skill_id: str | None = None) -> str:
    reserved = {"skillId": skill_id} if skill_id else None
    res = _apply(root, {"action": "save_skill", "skill": {"title": title, "body": body}}, reserved_ids=reserved)
    return str(res["affected"][0]["id"])


def _seed_binding(
    root: Path,
    *,
    skill_id: str,
    target: Mapping[str, Any],
    coverage: str = "self",
    operations: list[str] | None = None,
    purpose: str = "owner",
    match: str = "always",
    condition: str | None = None,
    group: str | None = None,
    order: int = 100,
    binding_id: str | None = None,
) -> str:
    bd: dict[str, Any] = {
        "skillId": skill_id,
        "target": dict(target),
        "coverage": coverage,
        "operations": operations or ["analyze"],
        "purpose": purpose,
        "match": match,
        "order": order,
    }
    if condition is not None:
        bd["condition"] = condition
    if group is not None:
        bd["group"] = group
    reserved = {"bindingId": binding_id} if binding_id else None
    res = _apply(root, {"action": "save_binding", "binding": bd}, reserved_ids=reserved)
    return str(res["affected"][0]["id"])


def _compact_json_bytes(data: Any) -> int:
    return len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _subprocess_cli(
    root: Path,
    *args: str,
    stdin_text: str | None = None,
    exe: str | None = None,
) -> subprocess.CompletedProcess[str]:
    cmd = [exe] if exe else [sys.executable, "-m", "second_brain"]
    cmd.extend(["--vault", str(root), "--json", *args])
    return subprocess.run(cmd, input=stdin_text, text=True, capture_output=True, timeout=15, encoding="utf-8")


def _cli_json(root: Path, action: str, payload: Any) -> dict[str, Any]:
    raw = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    res = run_cli(root, "personalization", "context", action, "--stdin", stdin=raw, json_flag=True)
    if res.returncode != 0:
        raise AssertionError(f"CLI context {action} failed ({res.returncode}): {res.stderr or res.stdout}")
    return json.loads(res.stdout)


def _cli_fail(tc: unittest.TestCase, root: Path, action: str, payload: str, *, code_hint: str | None = None) -> None:
    res = run_cli(root, "personalization", "context", action, "--stdin", stdin=payload, json_flag=True)
    tc.assertNotEqual(res.returncode, 0, f"Expected failure for {action}: {res.stdout}")
    if code_hint is not None:
        tc.assertIn(code_hint, res.stderr)


class ContextSkillsSelectionCLITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cases_data = json.loads(CASES_PATH.read_text(encoding="utf-8"))

    def test_real_subprocess_cli_and_check_exit_codes(self) -> None:
        with TemporaryDirectory() as tmp:
            with patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
                fx = build_context_skills_vault(Path(tmp) / "vault")
                root = fx["root"]
                for s_name, s_uuid in SKILL_UUIDS.items():
                    _seed_skill(root, title=f"Skill {s_name}", body=f"Body for {s_name}.", skill_id=s_uuid)
                for b_key, spec in self.cases_data["bindings"].items():
                    _seed_binding(
                        root,
                        skill_id=SKILL_UUIDS[spec["skill"]],
                        target=fx["targets"][spec["scope"]],
                        coverage=spec["coverage"],
                        operations=list(spec["operations"]),
                        purpose=spec["purpose"],
                        match=spec["match"],
                        condition=spec.get("condition"),
                        group=spec.get("group"),
                        order=spec["order"],
                        binding_id=BINDING_UUIDS[b_key],
                    )

            executables: list[str | None] = [None]
            installed = shutil.which("second-brain")
            if installed:
                executables.append(installed)

            case_by_id = {c["id"]: c for c in self.cases_data["cases"]}
            for exe in executables:
                for cid in ("C01", "C05", "C08", "C19"):
                    case = case_by_id[cid]
                    q = {
                        "target": fx["targets"][case["target"]],
                        "operation": case["operation"],
                        "audience": "owner",
                        "purpose": case["purpose"],
                    }
                    c_proc = _subprocess_cli(root, "personalization", "context", "candidates", "--stdin",
                                             stdin_text=json.dumps(q), exe=exe)
                    self.assertEqual(c_proc.returncode, 0, c_proc.stderr)
                    c_out = json.loads(c_proc.stdout)
                    votes = {BINDING_UUIDS[k]: v for k, v in case["votes"].items()}
                    r_proc = _subprocess_cli(
                        root, "personalization", "context", "resolve", "--stdin",
                        stdin_text=json.dumps({**q, "revision": c_out["revision"], "votes": votes}),
                        exe=exe,
                    )
                    self.assertEqual(r_proc.returncode, 0, r_proc.stderr)
                    r_out = json.loads(r_proc.stdout)
                    self.assertEqual(r_out["status"], case["expect"]["status"])
                    self.assertEqual(len(r_out["selected"]), len(case["expect"]["selected"]))
                    v_proc = _subprocess_cli(
                        root, "personalization", "context", "verify", "--stdin",
                        stdin_text=json.dumps({**q, "revision": c_out["revision"], "votes": votes}),
                        exe=exe,
                    )
                    self.assertEqual(v_proc.returncode, 0, v_proc.stderr)
                    v_out = json.loads(v_proc.stdout)
                    self.assertEqual(v_out["status"], r_out["status"])
                    self.assertTrue(all("body" not in row for row in v_out["selected"]))

            chk_ok = _subprocess_cli(root, "personalization", "context", "check", "--stdin", stdin_text="{}")
            self.assertEqual(chk_ok.returncode, 0, chk_ok.stderr)
            self.assertEqual(json.loads(chk_ok.stdout)["status"], "ok")

            # Issues -> exit 1
            b03_md = root / f"Settings/Workflows/Context/Bindings/{BINDING_UUIDS['b03']}.md"
            orig_b03 = b03_md.read_bytes()
            b03_md.write_bytes(orig_b03.replace(b"order: 100\n", b"order: 222\n"))
            chk_issues = _subprocess_cli(root, "personalization", "context", "check", "--stdin", stdin_text="{}")
            self.assertEqual(chk_issues.returncode, 1)
            self.assertEqual(json.loads(chk_issues.stdout)["status"], "issues")
            b03_md.write_bytes(orig_b03)

            # Incomplete -> exit 1 (restored in finally)
            skills_dir = root / "Settings/Workflows/Context/Skills"
            if os.geteuid() != 0:
                skills_dir.chmod(0o000)
                try:
                    chk_inc = _subprocess_cli(root, "personalization", "context", "check", "--stdin", stdin_text="{}")
                    self.assertEqual(chk_inc.returncode, 1)
                    self.assertEqual(json.loads(chk_inc.stdout)["status"], "incomplete")
                finally:
                    skills_dir.chmod(0o755)
            else:
                with patch("second_brain.personalization.context_repo.os.walk", side_effect=OSError("perm")):
                    res_inc = run_cli(root, "personalization", "context", "check", "--stdin", stdin="{}", json_flag=True)
                    self.assertEqual(res_inc.returncode, 1)

    def test_pagination_candidate_count_and_selected_skill_budgets(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, targets = fx["root"], fx["targets"]
            q_p = {"target": targets["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}

            # Exactly 1 record
            s1 = _seed_skill(root, title="Single", body="Body 1.")
            b1 = _seed_binding(root, skill_id=s1, target=targets["P"], order=10)
            p1 = _cli_json(root, "candidates", q_p)
            self.assertEqual((p1["total"], p1["offset"], p1["nextOffset"], len(p1["candidates"])), (1, 0, None, 1))
            self.assertEqual(p1["candidates"][0]["bindingId"], b1)

            # Multi-page (10 total -> 8 + 2)
            skills_10 = [s1] + [_seed_skill(root, title=f"S{i}", body=f"Body {i}.") for i in range(2, 11)]
            for idx, sid in enumerate(skills_10[1:], start=2):
                _seed_binding(root, skill_id=sid, target=targets["P"], match="when", condition=f"Cond {idx}", order=idx * 10)
            pg1 = _cli_json(root, "candidates", q_p)
            self.assertEqual((pg1["total"], pg1["offset"], pg1["nextOffset"], len(pg1["candidates"])), (10, 0, 8, 8))
            pg2 = _cli_json(root, "candidates", {**q_p, "offset": 8, "revision": pg1["revision"]})
            self.assertEqual((pg2["total"], pg2["offset"], pg2["nextOffset"], len(pg2["candidates"])), (10, 8, None, 2))

            # 4 distinct selected skills ok (even with 5th duplicate-skill binding); 5 distinct selected skills -> over_budget
            dup_bid = _seed_binding(root, skill_id=s1, target=targets["P"], match="always", group="dup-grp", order=500)
            pg_dup = _cli_json(root, "candidates", q_p)
            all_cands = pg_dup["candidates"] + _cli_json(root, "candidates", {**q_p, "offset": 8, "revision": pg_dup["revision"]})["candidates"]
            when_ids = [c["bindingId"] for c in all_cands if c["match"] == "when"]
            votes_4 = {bid: ("yes" if idx < 3 else "no") for idx, bid in enumerate(when_ids)}
            res_4 = _cli_json(root, "resolve", {**q_p, "revision": pg_dup["revision"], "votes": votes_4})
            self.assertEqual(res_4["status"], "ok")
            self.assertEqual(len(res_4["selected"]), 4)
            self.assertTrue(any(o["bindingId"] == dup_bid and o["reason"] == "duplicate" for o in res_4["omitted"]))

            votes_5 = {bid: ("yes" if idx < 4 else "no") for idx, bid in enumerate(when_ids)}
            res_5 = _cli_json(root, "resolve", {**q_p, "revision": pg_dup["revision"], "votes": votes_5})
            self.assertEqual(res_5["status"], "over_budget")
            self.assertEqual(res_5["selected"], [])
            self.assertEqual((res_5["count"], res_5["limit"], res_5["hint"]), (5, 4, "reduce_selected"))
            ver_5 = _cli_json(root, "verify", {**q_p, "revision": pg_dup["revision"], "votes": votes_5})
            self.assertEqual((ver_5["status"], ver_5["selected"], ver_5["hint"]), ("over_budget", [], "reduce_selected"))

            # 32 candidates ok vs 33 candidates -> over_budget (hint="narrow_scope")
            for idx in range(12, 33):
                sk = _seed_skill(root, title=f"Extra {idx}", body=f"Body {idx}.")
                _seed_binding(root, skill_id=sk, target=targets["P"], match="always", order=600 + idx)
            cand_32 = _cli_json(root, "candidates", q_p)
            self.assertEqual((cand_32["status"], cand_32["total"], len(cand_32["candidates"])), ("ok", 32, 8))

            sk_33 = _seed_skill(root, title="Extra 33", body="Body 33.")
            _seed_binding(root, skill_id=sk_33, target=targets["P"], match="always", order=900)
            cand_33 = _cli_json(root, "candidates", q_p)
            self.assertEqual(cand_33["status"], "over_budget")
            self.assertEqual(cand_33["candidates"], [])
            self.assertEqual((cand_33["count"], cand_33["limit"], cand_33["hint"]), (33, 32, "narrow_scope"))

    def test_exact_byte_boundaries_4096_page_and_40960_resolve(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, targets = fx["root"], fx["targets"]

            # Part A: 4096B page boundary on Q
            q_q = {"target": targets["Q"], "operation": "analyze", "audience": "owner", "purpose": "owner"}
            for i in range(7):
                sk = _seed_skill(root, title="T" * 96, body=f"Page body {i}.")
                _seed_binding(root, skill_id=sk, target=targets["Q"], match="when", condition="y" * 75, group="g" * 64, order=10 + i)
            sk_edge = _seed_skill(root, title="Edge", body="Edge body.")
            bid_edge = _seed_binding(root, skill_id=sk_edge, target=targets["Q"], match="when", condition="k", group="g", order=99)

            base_page = _cli_json(root, "candidates", q_q)
            self.assertEqual(len(base_page["candidates"]), 8)
            delta = 4096 - _compact_json_bytes(base_page)
            self.assertGreater(delta, 0)
            self.assertLessEqual(1 + delta, 240)

            _apply(root, {"action": "save_binding", "binding": {
                "id": bid_edge, "skillId": sk_edge, "target": targets["Q"], "coverage": "self",
                "operations": ["analyze"], "purpose": "owner", "match": "when",
                "condition": "k" * (1 + delta), "group": "g", "order": 99,
            }})
            exact_page = _cli_json(root, "candidates", q_q)
            self.assertEqual(_compact_json_bytes(exact_page), 4096)
            self.assertEqual((len(exact_page["candidates"]), exact_page["nextOffset"]), (8, None))

            _apply(root, {"action": "save_binding", "binding": {
                "id": bid_edge, "skillId": sk_edge, "target": targets["Q"], "coverage": "self",
                "operations": ["analyze"], "purpose": "owner", "match": "when",
                "condition": "k" * (2 + delta), "group": "g", "order": 99,
            }})
            split_p1 = _cli_json(root, "candidates", q_q)
            self.assertLessEqual(_compact_json_bytes(split_p1), 4096)
            self.assertEqual((len(split_p1["candidates"]), split_p1["nextOffset"]), (7, 7))
            split_p2 = _cli_json(root, "candidates", {**q_q, "offset": 7, "revision": split_p1["revision"]})
            self.assertEqual((len(split_p2["candidates"]), split_p2["nextOffset"]), (1, None))
            self.assertEqual(split_p2["candidates"][0]["bindingId"], bid_edge)

            # Part B: 40960B resolve boundary on Trip (4 distinct skills, JSON-escaped \n pushes total across 40960)
            q_trip = {"target": targets["Trip"], "operation": "analyze", "audience": "owner", "purpose": "owner"}
            for i in range(3):
                sk = _seed_skill(root, title=f"Heavy {i}", body=("a\n" * 3500) + "a")
                _seed_binding(root, skill_id=sk, target=targets["Trip"], match="always", order=10 + i)
            sk_tune = _seed_skill(root, title="Tuned", body=("a\n" * 2000) + "a")
            _seed_binding(root, skill_id=sk_tune, target=targets["Trip"], match="always", order=40)

            c_trip = _cli_json(root, "candidates", q_trip)
            r_base = _cli_json(root, "resolve", {**q_trip, "revision": c_trip["revision"], "votes": {}})
            self.assertEqual(r_base["status"], "ok")
            delta_r = 40960 - _compact_json_bytes(r_base)
            self.assertGreater(delta_r, 0)

            tuned_body = ("a\n" * 2000) + "a" + ("x" * delta_r)
            self.assertLessEqual(len(tuned_body.encode("utf-8")), 8192)
            _apply(root, {"action": "save_skill", "skill": {"id": sk_tune, "title": "Tuned", "body": tuned_body}})
            c_exact = _cli_json(root, "candidates", q_trip)
            r_exact = _cli_json(root, "resolve", {**q_trip, "revision": c_exact["revision"], "votes": {}})
            self.assertEqual(r_exact["status"], "ok")
            self.assertEqual(_compact_json_bytes(r_exact), 40960)
            self.assertEqual(len(r_exact["selected"]), 4)

            _apply(root, {"action": "save_skill", "skill": {"id": sk_tune, "title": "Tuned", "body": tuned_body + "x"}})
            c_over = _cli_json(root, "candidates", q_trip)
            r_over = _cli_json(root, "resolve", {**q_trip, "revision": c_over["revision"], "votes": {}})
            self.assertEqual(r_over["status"], "over_budget")
            self.assertEqual(r_over["selected"], [])
            self.assertEqual((r_over["bytes"], r_over["byteLimit"], r_over["hint"]), (40961, 40960, "reduce_selected"))

    def test_stale_revision_across_pages_and_strict_input_validation(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, targets = fx["root"], fx["targets"]
            q_p = {"target": targets["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}

            # 10 bindings so page 1 has 8 and last binding is on page 2
            bids: list[str] = []
            for idx in range(10):
                sk = _seed_skill(root, title=f"PgSkill {idx}", body=f"PgBody {idx}.")
                bids.append(_seed_binding(
                    root, skill_id=sk, target=targets["P"],
                    match="when" if idx == 0 else "always",
                    condition="Cond 0" if idx == 0 else None,
                    order=10 + idx,
                ))
            pg1 = _cli_json(root, "candidates", q_p)
            rev1 = pg1["revision"]

            # Mutate the last binding (on page 2) -> stale_revision on page 2 and resolve; stale_revision precedes invalid_decisions
            _apply(root, {"action": "pause", "id": bids[-1]})
            stale_pg2 = _cli_json(root, "candidates", {**q_p, "offset": 8, "revision": rev1})
            self.assertEqual(stale_pg2["status"], "stale_revision")
            stale_res = _cli_json(root, "resolve", {**q_p, "revision": rev1, "votes": {"wrong": "invalid"}})
            self.assertEqual(stale_res["status"], "stale_revision")
            self.assertEqual(stale_res["selected"], [])

            # Current revision + invalid/missing/extra votes -> invalid_decisions
            pg_cur = _cli_json(root, "candidates", q_p)
            cur_rev = pg_cur["revision"]
            for bad_votes in ({}, {bids[0]: "yes", bids[1]: "yes"}, {bids[0]: "maybe"}, {bids[0]: True}):
                _cli_fail(self, root, "resolve", json.dumps({**q_p, "revision": cur_rev, "votes": bad_votes}), code_hint="invalid_decisions")

            # Strict schema / CLI stdin limits
            _cli_fail(self, root, "candidates", json.dumps({**q_p, "offset": 1}), code_hint="invalid_fields")
            _cli_fail(self, root, "candidates", json.dumps({**q_p, "offset": 10, "revision": cur_rev}), code_hint="invalid_fields")
            _cli_fail(self, root, "candidates", json.dumps({**q_p, "offset": True}), code_hint="invalid_fields")
            _cli_fail(self, root, "candidates", json.dumps({**q_p, "extra": 1}), code_hint="invalid_fields")
            _cli_fail(self, root, "candidates", json.dumps({**q_p, "now": FIXED_NOW}), code_hint="invalid_fields")
            dup_json = '{"target":{"kind":"vault"},"operation":"analyze","audience":"owner","purpose":"owner","operation":"answer"}'
            _cli_fail(self, root, "candidates", dup_json)

            # Empty vault (Home) offset > 0 -> invalid_fields
            q_home = {"target": targets["Home"], "operation": "analyze", "audience": "owner", "purpose": "owner"}
            rev_home = _cli_json(root, "candidates", q_home)["revision"]
            _cli_fail(self, root, "candidates", json.dumps({**q_home, "offset": 1, "revision": rev_home}), code_hint="invalid_fields")

            # 65536B stdin accepted vs 65537B rejected
            base_q = json.dumps(q_home, separators=(",", ":"))
            pad_65536 = base_q[:-1] + (" " * (65536 - len(base_q.encode("utf-8")))) + "}"
            self.assertEqual(len(pad_65536.encode("utf-8")), 65536)
            self.assertEqual(_cli_json(root, "candidates", pad_65536)["status"], "none")
            _cli_fail(self, root, "candidates", pad_65536[:-1] + " }")

    def test_mode_independence_empty_vault_and_non_regression_isolation(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, targets = fx["root"], fx["targets"]
            q_p = {"target": targets["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}

            # 1. Empty vault -> none, zero context files created; context check exits 0 cleanly
            empty_c = _cli_json(root, "candidates", q_p)
            self.assertEqual(empty_c["status"], "none")
            self.assertEqual(empty_c["candidates"], [])
            empty_chk = run_cli(root, "personalization", "context", "check", "--stdin", stdin="{}", json_flag=True)
            self.assertEqual(empty_chk.returncode, 0, empty_chk.stderr)
            self.assertEqual(json.loads(empty_chk.stdout)["status"], "ok")
            self.assertFalse((root / "Settings/Workflows/Context").exists())
            self.assertFalse((root / "Settings/State/preferences/context").exists())

            # 2. Seed CS skill with unique canaries + P5 workflow rule
            sk_id = _seed_skill(root, title=CANARY_TITLE, body=CANARY_BODY)
            _seed_binding(
                root, skill_id=sk_id, target=targets["P"], coverage="subtree",
                operations=["analyze"], match="when", condition=CANARY_COND, group=CANARY_GROUP,
            )

            # enabled=True, proposals=False -> CS selection still active, proposals disabled
            _apply(root, {"action": "configure", "enabled": True, "proposals": False})
            c_no_prop = _cli_json(root, "candidates", q_p)
            self.assertEqual(c_no_prop["status"], "ok")
            with storage.vault_lock(root, write=False):
                book = p_api.load_context_book(root, now=FIXED_NOW)
                prev = p_api.context_preview_proposal(book, change={
                    "action": "save_skill", "skill": {"title": "New", "body": "Body."},
                })
                self.assertEqual(prev["status"], "disabled")

            # Seed Glossary term independently (via vault_api)
            g_rev = vault_api.glossary_owner_view(root)["revision"]  # type: ignore[attr-defined]
            g_save = {
                "action": "save",
                "term": "Релизный чек",
                "aliases": ["релиз чек"],
                "definition": "Проверка готовности сборки перед выпуском.",
                "scope": "direction",
                "scopeId": fx["ids"]["IT"],
            }
            g_rev = vault_api.glossary_owner_apply(root, g_save, g_rev)["revision"]  # type: ignore[attr-defined]

            # Matrix of Glossary vs CS modes
            def _glossary_lookup() -> dict[str, Any]:
                res = run_cli(
                    root, "glossary", "lookup", "--term", "релиз чек",
                    "--direction-id", fx["ids"]["IT"], json_flag=True,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                return json.loads(res.stdout)

            # Both on
            self.assertEqual(_glossary_lookup()["status"], "ok")
            self.assertEqual(_cli_json(root, "candidates", q_p)["status"], "ok")

            # Glossary on, CS off
            _apply(root, {"action": "configure", "enabled": False, "proposals": True})
            self.assertEqual(_glossary_lookup()["status"], "ok")
            self.assertEqual(_cli_json(root, "candidates", q_p)["status"], "disabled")

            # Glossary off, CS on
            _apply(root, {"action": "configure", "enabled": True, "proposals": True})
            vault_api.glossary_owner_apply(root, {"action": "configure", "enabled": False, "proposals": False}, g_rev)  # type: ignore[attr-defined]
            self.assertEqual(_glossary_lookup()["status"], "disabled")
            self.assertEqual(_cli_json(root, "candidates", q_p)["status"], "ok")

            # Both off
            _apply(root, {"action": "configure", "enabled": False, "proposals": False})
            self.assertEqual(_glossary_lookup()["status"], "disabled")
            self.assertEqual(_cli_json(root, "candidates", q_p)["status"], "disabled")
            _apply(root, {"action": "configure", "enabled": True, "proposals": True})
            g_rev2 = vault_api.glossary_owner_view(root)["revision"]  # type: ignore[attr-defined]
            vault_api.glossary_owner_apply(root, {"action": "configure", "enabled": True, "proposals": True}, g_rev2)  # type: ignore[attr-defined]

            # 3. Non-regression & zero canary leakage across search, show --brief, overview & MCP
            search_api.rebuild(root)
            for term in (CANARY_TITLE, CANARY_BODY, CANARY_COND, CANARY_GROUP):
                self.assertEqual(search_api.search(root, term), [])
                s_cli = run_cli(root, "search", term, "--brief", json_flag=True)
                self.assertEqual(json.loads(s_cli.stdout)["items"], [])

            for cmd_args in (
                ("show", fx["ids"]["P"], "--brief"),
                ("overview", "--brief"),
                ("overview", "--folders"),
                ("overview",),
            ):
                out_cli = run_cli(root, *cmd_args, json_flag=True)
                self.assertEqual(out_cli.returncode, 0, out_cli.stderr)
                for canary in (CANARY_TITLE, CANARY_BODY, CANARY_COND, CANARY_GROUP):
                    self.assertNotIn(canary, out_cli.stdout)

            server = SecondBrainMCPServer(root)
            self.addCleanup(server.close)
            init_res = server.handle_message(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}))
            tools_res = server.handle_message(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}))
            tool_names = [t["name"] for t in tools_res["result"]["tools"]]  # type: ignore[index]
            self.assertEqual([name for name in tool_names if "context" in name], ["context_bundle"])
            ov_res = server.call_tool("vault_overview", {})
            rg_res = server.call_tool("record_get", {"id": fx["ids"]["P"]})
            vs_res = server.call_tool("vault_search", {"query": CANARY_BODY})
            cb_res = server.call_tool("context_bundle", {"target": fx["targets"]["P"], "operation": "analyze"})
            self.assertNotIn(CANARY_BODY, json.dumps(cb_res, ensure_ascii=False))
            for blob in (init_res, tools_res, ov_res, rg_res, vs_res):
                text = json.dumps(blob, ensure_ascii=False)
                for canary in (CANARY_TITLE, CANARY_BODY, CANARY_COND, CANARY_GROUP):
                    self.assertNotIn(canary, text)

    def test_personalization_check_catches_invalid_scope_after_reparent_cs21(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid = _seed_skill(root, title="Проверка области", body="Тело.")
            bid = _seed_binding(root, skill_id=sid, target=fx["targets"]["P"], coverage="self")

            ok_res = _subprocess_cli(root, "personalization", "check")
            self.assertEqual(ok_res.returncode, 0, ok_res.stderr)
            ok_out = json.loads(ok_res.stdout)
            self.assertEqual((ok_out["status"], ok_out["issues"]), ("ok", []))
            self.assertIn("glossary", ok_out)
            self.assertIn("context", ok_out)

            p_rec = storage.read_record(storage.find_record(root, fx["ids"]["P"]))
            upd = _subprocess_cli(root, "update", fx["ids"]["P"], "--revision", p_rec["revision"], "--direction", fx["ids"]["Home"])
            self.assertEqual(upd.returncode, 0, upd.stderr)

            bad_sub = _subprocess_cli(root, "personalization", "check")
            self.assertEqual(bad_sub.returncode, 1, bad_sub.stdout)
            bad_out = json.loads(bad_sub.stdout)
            self.assertEqual(bad_out["status"], "needs_review")
            self.assertIn("context.invalid_scope", bad_out["issues"])

            bad_inproc = run_cli(root, "personalization", "check", json_flag=True)
            self.assertEqual(bad_inproc.returncode, 1)
            self.assertEqual(json.loads(bad_inproc.stdout), bad_out)

            _apply(root, {"action": "reconcile", "id": bid, "mode": "confirm_scope"})
            fixed_res = _subprocess_cli(root, "personalization", "check")
            self.assertEqual(fixed_res.returncode, 0, fixed_res.stderr)
            fixed_out = json.loads(fixed_res.stdout)
            self.assertEqual((fixed_out["status"], fixed_out["issues"]), ("ok", []))
            self.assertIn("glossary", fixed_out)
            self.assertIn("context", fixed_out)

    def test_cli_uniform_invalid_scope_across_shape_and_lookup_cs34(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            bad_targets = (
                ("bad_shape", {"kind": "source", "id": fx["ids"]["Blue"], "sourceKey": "bad key!"}),
                ("bad_lookup", {"kind": "source", "id": fx["ids"]["Blue"], "sourceKey": "nonexistent_key"}),
            )
            for label, bad_target in bad_targets:
                change = {
                    "action": "save_pair",
                    "skill": {"title": "Неверная цель", "body": "Текст."},
                    "binding": {"target": bad_target, "coverage": "self", "operations": ["analyze"], "match": "always"},
                }
                commands = (
                    ("candidates", {"target": bad_target, "operation": "analyze", "audience": "owner", "purpose": "owner"}),
                    ("resolve", {"target": bad_target, "operation": "analyze", "audience": "owner", "purpose": "owner", "revision": rev, "votes": {}}),
                    ("verify", {"target": bad_target, "operation": "analyze", "audience": "owner", "purpose": "owner", "revision": rev, "votes": {}}),
                    ("preview", {"audience": "owner", "change": change}),
                    ("propose", {"audience": "owner", "change": change, "revision": rev, "requestId": str(uuid.uuid4())}),
                )
                for action, payload in commands:
                    with self.subTest(case=label, action=action):
                        res = run_cli(
                            root, "personalization", "context", action, "--stdin",
                            stdin=json.dumps(payload, ensure_ascii=False), json_flag=True,
                        )
                        self.assertEqual(res.returncode, 0, (label, action, res.stderr, res.stdout))
                        parsed = json.loads(res.stdout)
                        self.assertEqual(parsed.get("status"), "invalid_scope", (label, action, parsed))


if __name__ == "__main__":
    unittest.main()
