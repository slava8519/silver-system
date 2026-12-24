"""CS6.C black-box proposal, lookup, retention, reconcile, fork/forget, and HTTP double-apply tests (A06-A10, A14)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import json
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
from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.personalization import api as p_api
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli, run_cli_json
    from .context_skills_fixture import FIXED_NOW, build_context_skills_vault
else:
    from cli_test_helpers import run_cli, run_cli_json
    from context_skills_fixture import FIXED_NOW, build_context_skills_vault

_BODY_CANARY = "SECRET_PROPOSAL_BODY_CANARY_8842"


def _fixed_clock(moment_utc: str) -> type[datetime]:
    moment = datetime.strptime(moment_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> _Clock:
            dt = moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)
            return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)

    return _Clock


def _utc_after(base_utc: str, **delta_kwargs: int) -> str:
    dt = datetime.strptime(base_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) + timedelta(**delta_kwargs)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _cli_ok(root: Path, action: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    out = run_cli_json(root, "personalization", "context", action, "--stdin", data=dict(payload), json_flag=True)
    assert isinstance(out, dict)
    return out


def _cli_err(tc: unittest.TestCase, root: Path, action: str, payload: Mapping[str, Any], code: str) -> None:
    res = run_cli(root, "personalization", "context", action, "--stdin", stdin=json.dumps(payload, ensure_ascii=False), json_flag=True)
    tc.assertNotEqual(res.returncode, 0, f"Expected non-zero exit for {action}: {res.stdout}")
    tc.assertIn(code, res.stderr)


def _owner_apply(root: Path, payload: Mapping[str, Any], *, now: str = FIXED_NOW) -> dict[str, Any]:
    rev = vault_api.context_owner_view(root, now=now)["revision"]
    return vault_api.context_owner_apply(root, payload, rev, now=now)


def _http_post(srv: Any, endpoint: str, data: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
    conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
    try:
        headers = {
            "Content-Type": "application/json",
            "Cookie": srv.owner.cookie,
            "Origin": f"http://127.0.0.1:{srv.server_port}",
            "X-Brain-Vault": srv.vault_binding,
        }
        conn.request("POST", f"/api/personalization/context/{endpoint}", json.dumps(data, ensure_ascii=False).encode("utf-8"), headers)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw.decode("utf-8")) if raw else {}
    finally:
        conn.close()


def _seed_control_receipts(root: Path, *, count: int, status: str, created_at: str) -> None:
    ctrl_path = root / "Settings/State/preferences/context/control.json"
    ctrl = json.loads(ctrl_path.read_text(encoding="utf-8"))
    receipts: dict[str, Any] = {}
    dummy_pid = str(uuid.uuid4())
    for idx in range(count):
        req_id = f"{idx:08x}-0000-4000-8000-{idx:012x}"
        receipts[req_id] = {
            "id": dummy_pid,
            "revision": "a" * 64,
            "fingerprint": "b" * 64,
            "createdAt": created_at,
            "status": status,
        }
    ctrl["receipts"] = receipts
    ctrl["generation"] = str(uuid.uuid4())
    ctrl_no_seal = {k: v for k, v in ctrl.items() if k != "seal"}
    ctrl["seal"] = p_api.context_digest(ctrl_no_seal)
    ctrl_path.write_text(json.dumps(ctrl, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


class ContextSkillsProposalsTests(unittest.TestCase):
    def test_lookup_by_id_and_normalized_title_zero_bodies(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]

            # Empty vault lookup creates zero files
            miss_empty = vault_api.context_preview(root, {"audience": "owner", "lookup": {"kind": "context_skill", "id": str(uuid.uuid4())}})
            self.assertEqual(miss_empty, {"status": "missing"})
            self.assertFalse((root / "Settings/Workflows/Context").exists())
            self.assertFalse((root / "Settings/State/preferences/context").exists())

            pair = _owner_apply(root, {
                "action": "save_pair",
                "skill": {"title": "Проверка стойкости ﬁ", "body": _BODY_CANARY},
                "binding": {
                    "target": fx["targets"]["Perf"], "coverage": "subtree",
                    "operations": ["analyze"], "purpose": "owner", "match": "always",
                },
            })
            sid = next(r["id"] for r in pair["affected"] if r["kind"] == "context_skill")
            bid = next(r["id"] for r in pair["affected"] if r["kind"] == "context_binding")

            # Lookup by ID: active skill & binding, paused skill & binding, zero bodies returned
            for kind, rec_id in (("context_skill", sid), ("context_binding", bid)):
                q = {"audience": "owner", "lookup": {"kind": kind, "id": rec_id}}
                for res in (vault_api.context_preview(root, q), _cli_ok(root, "preview", q)):
                    self.assertEqual(res["status"], "reference")
                    self.assertEqual((res["kind"], res["id"], res["recordStatus"], res["version"]), (kind, rec_id, "active", 1))
                    self.assertRegex(res["revision"], r"^[0-9a-f]{64}$")
                    self.assertNotIn("body", res)
                    self.assertNotIn(_BODY_CANARY, json.dumps(res, ensure_ascii=False))

            # Lookup by exact NFKC + whitespace + casefold title
            title_q = {"audience": "owner", "lookup": {"kind": "context_skill", "title": "  ПРОВЕРКА\u00a0\u00a0стойкости   fi  "}}
            for res in (vault_api.context_preview(root, title_q), _cli_ok(root, "preview", title_q)):
                self.assertEqual(res["status"], "reference")
                self.assertEqual(res["id"], sid)
                self.assertNotIn("body", res)
                self.assertNotIn(_BODY_CANARY, json.dumps(res, ensure_ascii=False))

            # Paused skill: ID lookup -> recordStatus="paused", title lookup -> missing
            _owner_apply(root, {"action": "pause", "id": sid})
            paused_id = _cli_ok(root, "preview", {"audience": "owner", "lookup": {"kind": "context_skill", "id": sid}})
            self.assertEqual((paused_id["status"], paused_id["recordStatus"]), ("reference", "paused"))
            self.assertEqual(vault_api.context_preview(root, title_q), {"status": "missing"})
            _owner_apply(root, {"action": "resume", "id": sid})

            # Needs review -> needs_review (zero body)
            skill_md = root / f"Settings/Workflows/Context/Skills/{sid}.md"
            orig_md = skill_md.read_bytes()
            skill_md.write_bytes(orig_md.replace(_BODY_CANARY.encode("utf-8"), b"Tampered"))
            nr_q = {"audience": "owner", "lookup": {"kind": "context_skill", "id": sid}}
            self.assertEqual(vault_api.context_preview(root, nr_q), {"status": "needs_review", "kind": "context_skill", "id": sid})
            self.assertEqual(_cli_ok(root, "preview", nr_q), {"status": "needs_review", "kind": "context_skill", "id": sid})
            skill_md.write_bytes(orig_md)

            # Ambiguous NFKC+whitespace+casefold titles across two active skills -> ambiguous
            sid_dup = _owner_apply(root, {
                "action": "save_skill",
                "skill": {"title": "проверка   СТОЙКОСТИ fi", "body": "Другое тело."},
            })["affected"][0]["id"]
            self.assertEqual(vault_api.context_preview(root, title_q), {"status": "ambiguous"})
            self.assertEqual(_cli_ok(root, "preview", title_q), {"status": "ambiguous"})
            _owner_apply(root, {"action": "forget", "id": sid_dup})

            # Revoked -> missing
            _owner_apply(root, {"action": "revoke", "id": sid})
            self.assertEqual(vault_api.context_preview(root, {"audience": "owner", "lookup": {"kind": "context_skill", "id": sid}}), {"status": "missing"})
            self.assertEqual(_cli_ok(root, "preview", title_q), {"status": "missing"})

    def test_preview_propose_save_variants_idempotency_conflict_and_dedup(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            inbox_before = tuple((root / "Inbox").rglob("*"))

            # 1. save_pair preview creates zero files; propose initializes control.json & Proposals/<id>.md only
            pair_change = {
                "action": "save_pair",
                "skill": {"title": "Проверка стойкости", "body": "Раздели замеры на 2 и 24 часа."},
                "binding": {
                    "target": fx["targets"]["Perf"], "coverage": "subtree",
                    "operations": ["analyze"], "purpose": "owner",
                    "match": "when", "condition": "Когда сравниваешь стойкость", "order": 100,
                },
            }
            prev_pair = _cli_ok(root, "preview", {"audience": "owner", "change": pair_change})
            self.assertEqual(prev_pair["status"], "preview")
            self.assertRegex(prev_pair["revision"], r"^[0-9a-f]{64}$")
            self.assertFalse((root / "Settings/Workflows/Context").exists())
            self.assertFalse((root / "Settings/State/preferences/context").exists())

            req1 = str(uuid.uuid4())
            prop_req = {"audience": "owner", "change": pair_change, "revision": prev_pair["revision"], "requestId": req1}
            prop1 = _cli_ok(root, "propose", prop_req)
            self.assertEqual(prop1["status"], "proposed")
            self.assertEqual(prop1["requestId"], req1)
            pid1 = prop1["proposalId"]
            self.assertEqual(tuple((root / "Inbox").rglob("*")), inbox_before)
            self.assertEqual(vault_api.context_candidates(root, {
                "target": fx["targets"]["Sample"], "operation": "analyze", "audience": "owner", "purpose": "owner",
            })["status"], "none")
            prop_md_text = (root / f"Settings/Workflows/Context/Proposals/{pid1}.md").read_text(encoding="utf-8")
            self.assertIn("\n# Проверка стойкости\n\nРаздели замеры на 2 и 24 часа.\n", prop_md_text)
            self.assertNotIn("Раздели замеры", prop_md_text.splitlines()[4])

            # 2. Idempotent requestId leaves generation unchanged; changed payload -> conflict
            ctrl_path = root / "Settings/State/preferences/context/control.json"
            gen_before = json.loads(ctrl_path.read_text(encoding="utf-8"))["generation"]
            self.assertEqual(vault_api.context_propose(root, prop_req), prop1)
            self.assertEqual(_cli_ok(root, "propose", prop_req), prop1)
            self.assertEqual(json.loads(ctrl_path.read_text(encoding="utf-8"))["generation"], gen_before)

            conflict_req = {**prop_req, "change": {**pair_change, "skill": {"title": "Другое", "body": "Другое тело"}}}
            with self.assertRaisesRegex(ValueError, "conflict"):
                vault_api.context_propose(root, conflict_req)
            _cli_err(self, root, "propose", conflict_req, "conflict")

            # 3. Deduplicated pending change under a new requestId reuses pid1 and updates both receipts on accept
            prev_dup = vault_api.context_preview(root, {"audience": "owner", "change": pair_change})
            req_dup = str(uuid.uuid4())
            prop_dup = vault_api.context_propose(root, {
                "audience": "owner", "change": pair_change, "revision": prev_dup["revision"], "requestId": req_dup,
            })
            self.assertEqual(prop_dup["proposalId"], pid1)
            self.assertEqual(vault_api.context_owner_proposals(root, now=FIXED_NOW)["total"], 1)

            acc = _owner_apply(root, {"action": "accept", "id": pid1})
            sid = next(r["id"] for r in acc["affected"] if r["kind"] == "context_skill")
            bid = next(r["id"] for r in acc["affected"] if r["kind"] == "context_binding")
            receipts = p_api.load_context_book(root, now=FIXED_NOW).control["receipts"]
            self.assertEqual((receipts[req1]["status"], receipts[req_dup]["status"]), ("accepted", "accepted"))

            # 4. save_skill (edit existing) & save_binding (new + edit existing) via subprocess CLI as well
            s_ref = _cli_ok(root, "preview", {"audience": "owner", "lookup": {"kind": "context_skill", "id": sid}})
            edit_sk = {"action": "save_skill", "skill": {"id": sid, "revision": s_ref["revision"], "title": "Стойкость v2", "body": "Новый текст 2ч/24ч."}}
            prev_sk = vault_api.context_preview(root, {"audience": "owner", "change": edit_sk})
            self.assertEqual(prev_sk["affectedBindings"], 1)
            prop_sk = vault_api.context_propose(root, {"audience": "owner", "change": edit_sk, "revision": prev_sk["revision"], "requestId": str(uuid.uuid4())})
            _owner_apply(root, {"action": "accept", "id": prop_sk["proposalId"]})
            self.assertEqual(vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["version"], 2)

            b_ref = _cli_ok(root, "preview", {"audience": "owner", "lookup": {"kind": "context_binding", "id": bid}})
            edit_bd = {
                "action": "save_binding",
                "binding": {
                    "id": bid, "revision": b_ref["revision"], "skillId": sid, "target": fx["targets"]["Perf"],
                    "coverage": "subtree", "operations": ["analyze"], "purpose": "owner", "match": "always", "order": 40,
                },
            }
            exe = shutil.which("second-brain")
            cmd_base = [exe] if exe else [sys.executable, "-m", "second_brain"]
            p_prev = subprocess.run(
                [*cmd_base, "--vault", str(root), "--json", "personalization", "context", "preview", "--stdin"],
                input=json.dumps({"audience": "owner", "change": edit_bd}),
                text=True, capture_output=True, timeout=15, encoding="utf-8",
            )
            self.assertEqual(p_prev.returncode, 0, p_prev.stderr)
            prev_bd = json.loads(p_prev.stdout)
            req_bd = str(uuid.uuid4())
            p_prop = subprocess.run(
                [*cmd_base, "--vault", str(root), "--json", "personalization", "context", "propose", "--stdin"],
                input=json.dumps({"audience": "owner", "change": edit_bd, "revision": prev_bd["revision"], "requestId": req_bd}),
                text=True, capture_output=True, timeout=15, encoding="utf-8",
            )
            self.assertEqual(p_prop.returncode, 0, p_prop.stderr)
            p_rcpt = subprocess.run(
                [*cmd_base, "--vault", str(root), "--json", "personalization", "context", "receipt", "--stdin"],
                input=json.dumps({"audience": "owner", "requestId": req_bd}),
                text=True, capture_output=True, timeout=15, encoding="utf-8",
            )
            self.assertEqual(p_rcpt.returncode, 0, p_rcpt.stderr)
            self.assertEqual(json.loads(p_rcpt.stdout)["status"], "proposed")

    def test_caps_retention_pruning_disabled_modes_and_receipt_gone(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]

            # Disabled via withoutPersonalization / audience / proposals=false / enabled=false
            sample_chg = {"action": "save_skill", "skill": {"title": "Проверка", "body": "Тело"}}
            for payload in (
                {"audience": "owner", "withoutPersonalization": True, "change": sample_chg},
                {"audience": "third_party", "change": sample_chg},
                {"audience": "owner", "withoutPersonalization": True, "lookup": {"kind": "context_skill", "id": str(uuid.uuid4())}},
            ):
                self.assertEqual(vault_api.context_preview(root, payload), {"status": "disabled"})
                self.assertEqual(_cli_ok(root, "preview", payload), {"status": "disabled"})
            self.assertEqual(vault_api.context_receipt(root, {"audience": "owner", "withoutPersonalization": True, "requestId": str(uuid.uuid4())}), {"status": "disabled"})
            self.assertFalse((root / "Settings/Workflows/Context").exists())

            # 20 open proposals cap -> 21st gives queue_full without eviction
            pids: list[str] = []
            reqs: list[str] = []
            for idx in range(20):
                chg = {"action": "save_skill", "skill": {"title": f"Предложение {idx}", "body": f"Текст {idx}"}}
                prev = vault_api.context_preview(root, {"audience": "owner", "change": chg})
                req_id = str(uuid.uuid4())
                prop = vault_api.context_propose(root, {"audience": "owner", "change": chg, "revision": prev["revision"], "requestId": req_id})
                pids.append(prop["proposalId"])
                reqs.append(req_id)

            chg21 = {"action": "save_skill", "skill": {"title": "Лишнее 21", "body": "Текст 21"}}
            prev21 = vault_api.context_preview(root, {"audience": "owner", "change": chg21})
            req21 = str(uuid.uuid4())
            with self.assertRaisesRegex(ValueError, "queue_full"):
                vault_api.context_propose(root, {"audience": "owner", "change": chg21, "revision": prev21["revision"], "requestId": req21})
            _cli_err(self, root, "propose", {"audience": "owner", "change": chg21, "revision": prev21["revision"], "requestId": req21}, "queue_full")
            self.assertEqual(vault_api.context_owner_proposals(root, now=FIXED_NOW)["total"], 20)
            self.assertEqual(vault_api.context_receipt(root, {"audience": "owner", "requestId": req21}), {"status": "missing"})

            # proposals=False -> preview/propose/receipt return disabled; enabled=False -> disabled
            _owner_apply(root, {"action": "configure", "enabled": True, "proposals": False})
            self.assertEqual(_cli_ok(root, "preview", {"audience": "owner", "change": chg21}), {"status": "disabled"})
            self.assertEqual(_cli_ok(root, "propose", {"audience": "owner", "change": chg21, "revision": prev21["revision"], "requestId": req21}), {"status": "disabled"})
            self.assertEqual(_cli_ok(root, "receipt", {"audience": "owner", "requestId": reqs[0]}), {"status": "disabled"})
            _owner_apply(root, {"action": "configure", "enabled": False, "proposals": True})
            self.assertEqual(vault_api.context_preview(root, {"audience": "owner", "change": chg21}), {"status": "disabled"})
            _owner_apply(root, {"action": "configure", "enabled": True, "proposals": True})

            # Receipt proposed -> forget -> gone for 30 days -> missing at day 30
            self.assertEqual(_cli_ok(root, "receipt", {"audience": "owner", "requestId": reqs[0]})["proposalId"], pids[0])
            _owner_apply(root, {"action": "forget", "id": pids[0]})
            self.assertEqual(_cli_ok(root, "receipt", {"audience": "owner", "requestId": reqs[0]}), {"status": "gone"})
            just_before_30d = _utc_after(FIXED_NOW, days=30, seconds=-1)
            at_30d = _utc_after(FIXED_NOW, days=30)
            with patch("second_brain.personalization.context_model.datetime", _fixed_clock(just_before_30d)):
                self.assertEqual(vault_api.context_receipt(root, {"audience": "owner", "requestId": reqs[0]}), {"status": "gone"})
                self.assertEqual(_cli_ok(root, "propose", {"audience": "owner", "change": chg21, "revision": prev21["revision"], "requestId": reqs[0]}), {"status": "gone"})
            with patch("second_brain.personalization.context_model.datetime", _fixed_clock(at_30d)):
                self.assertEqual(vault_api.context_receipt(root, {"audience": "owner", "requestId": reqs[0]}), {"status": "missing"})

            # Forget remaining open proposals to isolate 10000 receipts cap & 30d closed pruning
            for pid in pids[1:]:
                _owner_apply(root, {"action": "forget", "id": pid})

            # 10000 proposed receipts -> queue_full without eviction
            _seed_control_receipts(root, count=10000, status="proposed", created_at=FIXED_NOW)
            prev_cap = vault_api.context_preview(root, {"audience": "owner", "change": chg21})
            with self.assertRaisesRegex(ValueError, "queue_full"):
                vault_api.context_propose(root, {"audience": "owner", "change": chg21, "revision": prev_cap["revision"], "requestId": str(uuid.uuid4())})
            ctrl_after = json.loads((root / "Settings/State/preferences/context/control.json").read_text(encoding="utf-8"))
            self.assertEqual(len(ctrl_after["receipts"]), 10000)

            # 10000 closed (accepted) receipts at FIXED_NOW: blocked at +29d23h59m59s, pruned at +30d
            _seed_control_receipts(root, count=10000, status="accepted", created_at=FIXED_NOW)
            with patch("second_brain.personalization.context_model.datetime", _fixed_clock(just_before_30d)):
                prev_b = vault_api.context_preview(root, {"audience": "owner", "change": chg21})
                with self.assertRaisesRegex(ValueError, "queue_full"):
                    vault_api.context_propose(root, {"audience": "owner", "change": chg21, "revision": prev_b["revision"], "requestId": str(uuid.uuid4())})
            with patch("second_brain.personalization.context_model.datetime", _fixed_clock(at_30d)):
                prev_p = vault_api.context_preview(root, {"audience": "owner", "change": chg21})
                ok_pruned = vault_api.context_propose(root, {"audience": "owner", "change": chg21, "revision": prev_p["revision"], "requestId": str(uuid.uuid4())})
                self.assertEqual(ok_pruned["status"], "proposed")
                ctrl_pruned = json.loads((root / "Settings/State/preferences/context/control.json").read_text(encoding="utf-8"))
                self.assertEqual(len(ctrl_pruned["receipts"]), 1)

    def test_stale_base_revision_reparenting_and_reject_tampered_stale(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            pair = _owner_apply(root, {
                "action": "save_pair",
                "skill": {"title": "Маршрут поездки", "body": "Учитывай не более 1 пересадки."},
                "binding": {"target": fx["targets"]["Trip"], "coverage": "self", "operations": ["prepare"], "match": "always"},
            })
            sid = next(r["id"] for r in pair["affected"] if r["kind"] == "context_skill")
            bid = next(r["id"] for r in pair["affected"] if r["kind"] == "context_binding")

            sk_rev = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["revision"]
            bd_rev = vault_api.context_owner_detail(root, bid, now=FIXED_NOW)["revision"]

            chg_sk = {"action": "save_skill", "skill": {"id": sid, "revision": sk_rev, "title": "Маршрут v2", "body": "Не более 1 пересадки и 40 мин запаса."}}
            chg_bd = {"action": "save_binding", "binding": {"id": bid, "revision": bd_rev, "skillId": sid, "target": fx["targets"]["Trip"], "coverage": "self", "operations": ["prepare", "analyze"], "match": "always"}}
            chg_pair_p = {"action": "save_pair", "skill": {"title": "Новый для P", "body": "Тело для P"}, "binding": {"target": fx["targets"]["P"], "coverage": "self", "operations": ["analyze"], "match": "always"}}

            p_sk = vault_api.context_propose(root, {"audience": "owner", "change": chg_sk, "revision": vault_api.context_preview(root, {"audience": "owner", "change": chg_sk})["revision"], "requestId": str(uuid.uuid4())})["proposalId"]
            p_bd = vault_api.context_propose(root, {"audience": "owner", "change": chg_bd, "revision": vault_api.context_preview(root, {"audience": "owner", "change": chg_bd})["revision"], "requestId": str(uuid.uuid4())})["proposalId"]
            p_rp = vault_api.context_propose(root, {"audience": "owner", "change": chg_pair_p, "revision": vault_api.context_preview(root, {"audience": "owner", "change": chg_pair_p})["revision"], "requestId": str(uuid.uuid4())})["proposalId"]

            # Owner updates skill & binding, and re-parents P from IT to Home
            _owner_apply(root, {"action": "save_skill", "skill": {"id": sid, "title": "Маршрут (владелец)", "body": "Текст владельца."}})
            _owner_apply(root, {"action": "save_binding", "binding": {"id": bid, "skillId": sid, "target": fx["targets"]["Trip"], "coverage": "self", "operations": ["prepare"], "match": "always", "order": 120}})
            p_rec = storage.read_record(storage.find_record(root, fx["ids"]["P"]))
            storage.edit(root, fx["ids"]["P"], p_rec["revision"], {"direction": fx["ids"]["Home"]})

            for pid in (p_sk, p_bd, p_rp):
                with self.assertRaisesRegex(ValueError, "stale_revision"):
                    _owner_apply(root, {"action": "accept", "id": pid})

            # Reject succeeds even on stale AND disk-tampered proposal, leaving active skill intact
            prop_md = root / f"Settings/Workflows/Context/Proposals/{p_sk}.md"
            prop_md.write_bytes(prop_md.read_bytes().replace("40 мин запаса".encode("utf-8"), "Подмена".encode("utf-8")))
            with self.assertRaisesRegex(ValueError, "needs_review"):
                _owner_apply(root, {"action": "accept", "id": p_sk})
            rej = _owner_apply(root, {"action": "reject", "id": p_sk})
            self.assertEqual(rej["status"], "rejected")
            self.assertEqual(vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["body"], "Текст владельца.")

    def test_obsidian_reconcile_accept_edit_fork_forget_and_http_double_click(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]

            # Seed proposal -> accept with owner edit -> creates active skill on P and binding on Q
            chg = {
                "action": "save_pair",
                "skill": {"title": "Готовность релиза", "body": "Черновик от ИИ."},
                "binding": {"target": fx["targets"]["P"], "coverage": "subtree", "operations": ["analyze"], "match": "when", "condition": "Когда оцениваем релиз"},
            }
            prev = vault_api.context_preview(root, {"audience": "owner", "change": chg})
            prop = vault_api.context_propose(root, {"audience": "owner", "change": chg, "revision": prev["revision"], "requestId": str(uuid.uuid4())})
            pid, req_id = prop["proposalId"], prop["requestId"]
            edited = {
                "action": "save_pair",
                "skill": {"title": "Готовность релиза", "body": "Сверь критический путь, блокеры и регресс."},
                "binding": {"target": fx["targets"]["P"], "coverage": "subtree", "operations": ["analyze"], "match": "when", "condition": "Когда оцениваем выпуск в срок"},
            }
            acc = _owner_apply(root, {"action": "accept", "id": pid, "change": edited})
            sid = next(r["id"] for r in acc["affected"] if r["kind"] == "context_skill")
            bid_p = next(r["id"] for r in acc["affected"] if r["kind"] == "context_binding")
            sk_detail = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)
            self.assertEqual(sk_detail["origin"], "owner_entry")
            self.assertEqual(sk_detail["body"], "Сверь критический путь, блокеры и регресс.")

            bid_q = _owner_apply(root, {
                "action": "save_binding",
                "binding": {"skillId": sid, "target": fx["targets"]["Q"], "coverage": "self", "operations": ["analyze"], "match": "always"},
            })["affected"][0]["id"]

            # 1. Obsidian external edit without changing H1 -> detail diff -> reconcile(accept_edit & return_approved & confirm_scope)
            skill_md = root / f"Settings/Workflows/Context/Skills/{sid}.md"
            skill_md.write_bytes(skill_md.read_bytes().replace("блокеры и регресс".encode("utf-8"), "блокеры, стенды и регресс".encode("utf-8")))
            diff_detail = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)
            self.assertEqual(diff_detail["status"], "needs_review")
            self.assertIn("блокеры и регресс.", diff_detail["approvedText"])
            self.assertIn("блокеры, стенды и регресс.", diff_detail["currentText"])

            rev_rec = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            rec_prev = vault_api.context_owner_preview(root, {"action": "reconcile", "id": sid, "mode": "accept_edit"}, rev_rec, now=FIXED_NOW)
            self.assertIn("diff", rec_prev["before"])
            self.assertEqual(len(rec_prev["before"]["bindings"]), 2)
            _owner_apply(root, {"action": "reconcile", "id": sid, "mode": "accept_edit"})
            self.assertEqual(vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["version"], 2)

            bind_q_md = root / f"Settings/Workflows/Context/Bindings/{bid_q}.md"
            orig_q_bytes = bind_q_md.read_bytes()
            bind_q_md.write_bytes(orig_q_bytes.replace(b"order: 100", b"order: 333"))
            self.assertEqual(vault_api.context_owner_detail(root, bid_q, now=FIXED_NOW)["status"], "needs_review")
            _owner_apply(root, {"action": "reconcile", "id": bid_q, "mode": "return_approved"})
            self.assertEqual(bind_q_md.read_bytes(), orig_q_bytes)
            self.assertEqual(vault_api.context_owner_detail(root, bid_q, now=FIXED_NOW)["version"], 1)

            p_rec = storage.read_record(storage.find_record(root, fx["ids"]["P"]))
            storage.edit(root, fx["ids"]["P"], p_rec["revision"], {"direction": fx["ids"]["Home"]})
            self.assertEqual(vault_api.context_owner_detail(root, bid_p, now=FIXED_NOW)["status"], "needs_review")
            _owner_apply(root, {"action": "reconcile", "id": bid_p, "mode": "confirm_scope"})
            self.assertEqual(vault_api.context_owner_detail(root, bid_p, now=FIXED_NOW)["status"], "active")

            # 2. HTTP double-click apply on fork -> 200 then 409 review_required
            srv, thread = start_background(root)
            self.addCleanup(stop_background, srv, thread)
            rev_http = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            fork_payload = {"action": "fork", "id": bid_p, "skill": {"title": "Форк для P", "body": "Независимая методика P."}}
            st_prev, p_body = _http_post(srv, "preview", {"payload": fork_payload, "revision": rev_http})
            self.assertEqual(st_prev, 200, p_body)
            apply_body = {"payload": fork_payload, "revision": rev_http, "token": p_body["token"]}
            st_ok, res_fork = _http_post(srv, "apply", apply_body)
            self.assertEqual(st_ok, 200, res_fork)
            st_dup, res_dup = _http_post(srv, "apply", apply_body)
            self.assertEqual((st_dup, res_dup["error"]), (409, "review_required"))

            # 3. Forget original skill -> exact consequence list in preview; bid_q & pid deleted, forked bid_p preserved, receipt gone
            rev_f = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            f_prev = vault_api.context_owner_preview(root, {"action": "forget", "id": sid}, rev_f, now=FIXED_NOW)
            self.assertEqual(set(f_prev["before"]["forgetPlan"]["ids"]), {sid, bid_q, pid})
            self.assertEqual(f_prev["before"]["forgetPlan"]["bindingsCount"], 1)
            self.assertEqual(f_prev["before"]["forgetPlan"]["proposalsCount"], 1)
            self.assertEqual(f_prev["before"]["forgetPlan"]["anonymizedBindingsCount"], 1)
            self.assertEqual(f_prev["before"]["forgetPlan"]["versionsCount"], 4)
            self.assertTrue(any("обезличены" in w for w in f_prev["warnings"]), f_prev["warnings"])
            _owner_apply(root, {"action": "forget", "id": sid})
            self.assertEqual(vault_api.context_owner_detail(root, bid_p, now=FIXED_NOW)["status"], "active")
            with self.assertRaisesRegex(ValueError, "missing"):
                vault_api.context_owner_detail(root, bid_q, now=FIXED_NOW)
            self.assertFalse((root / f"Settings/Workflows/Context/Proposals/{pid}.md").exists())
            self.assertFalse((root / f"Settings/State/preferences/context/{pid}.json").exists())
            self.assertEqual(vault_api.context_receipt(root, {"audience": "owner", "requestId": req_id}), {"status": "gone"})


if __name__ == "__main__":
    unittest.main()
