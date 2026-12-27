"""Tests for P5 v1 -> Glossary v2 migration preview, apply, idempotency, and rollback (GL-A16)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import uuid

from second_brain.core import state_store, storage
from second_brain.personalization.glossary_model import STRICT_UTC_RE, glossary_digest
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli
else:
    from cli_test_helpers import run_cli

ROOT = Path(__file__).resolve().parents[1]


def _snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _seed_1609ba2_archive(dest: Path) -> None:
    archive = subprocess.check_output(["git", "archive", "1609ba2", "second_brain"], cwd=ROOT)
    subprocess.run(["tar", "-xf", "-", "-C", str(dest)], input=archive, check=True)


def _seed_mixed_p5_vault(p5_code: Path, vault: Path) -> dict[str, str]:
    script = """
import sys
from pathlib import Path
from second_brain.core import storage
from second_brain.personalization import api, model, repository, transitions

root = storage.initialize(Path(sys.argv[1]))
d1 = storage.read_record(storage.create(root, "direction", "IT"))["id"]
d2 = storage.read_record(storage.create(root, "direction", "Personal"))["id"]
p1 = storage.read_record(storage.create(root, "project", "Alpha", direction=d1))["id"]
p_dead = storage.read_record(storage.create(root, "project", "GoneProj", direction=d2))["id"]

for data in [
    dict(action="configure", enabled=True, learning=False, proposals=True),
    dict(action="save", operation="glossary", key="glossary.term", scope="direction", scope_id=d1, term="DTO", value="Data Transfer Object"),
    dict(action="save", operation="glossary", key="glossary.term", scope="project", scope_id=p1, term="SLA", value="Service Level Agreement", valid_until="2027-01-01T00:00:00Z"),
    dict(action="save", operation="glossary", key="glossary.term", scope="direction", scope_id=d1, term="REJ", value="Rejected Term"),
    dict(action="save", operation="glossary", key="glossary.term", scope="direction", scope_id=d1, term="REV", value="Revoked Term"),
    dict(action="save", operation="glossary", key="glossary.term", scope="project", scope_id=p_dead, term="BRK", value="Broken Scope Term"),
    dict(action="save", operation="glossary", key="glossary.term", scope="direction", scope_id=d1, term="TMP", value="Tampered Term"),
    dict(action="save", operation="ask", key="answer.detail", scope="vault", value="brief"),
]:
    api.owner_apply(root, data, api.owner_preview(root, data)["revision"])

view = api.owner_view(root)
by_term = {i.get("term"): i["id"] for i in view["items"] if i.get("term")}
api.owner_apply(root, {"action": "pause", "id": by_term["SLA"]}, api.owner_preview(root, {"action": "pause", "id": by_term["SLA"]})["revision"])
for term in ("REJ", "REV"):
    api.owner_apply(root, {"action": "revoke", "id": by_term[term]}, api.owner_preview(root, {"action": "revoke", "id": by_term[term]})["revision"])
r_rej = api.owner_apply(root, {"action": "restore", "id": by_term["REJ"]}, api.owner_preview(root, {"action": "restore", "id": by_term["REJ"]})["revision"])["id"]
api.owner_apply(root, {"action": "reject", "id": r_rej}, api.owner_preview(root, {"action": "reject", "id": r_rej})["revision"])

# Add a non-glossary preference proposal receipt before direct feedback seeding (propose runs reconcile).
pr = api.read(root, {"action": "preview", "audience": "owner", "operation": "ask", "key": "answer.detail", "scope": "vault", "value": "detailed"})
api.propose(root, {"action": "propose", "audience": "owner", "revision": pr["revision"], "request_id": "22222222-2222-4222-8222-222222222222", "operation": "ask", "key": "answer.detail", "scope": "vault", "value": "detailed"})

# Seed feedback-origin proposed card with fractional-second timestamp + receipt, plus workflow card.
with storage.write_lock(root):
    book = repository.load(root)
    book.now = "2026-12-20T10:15:30.123456Z"
    prop = transitions.create(book, {"operation": "glossary", "key": "glossary.term", "scope": "direction", "scope_id": d1, "term": "CANARY", "value": "Canary release"}, "feedback", "proposed", signal_count=2)
    req_id = "11111111-1111-4111-8111-111111111111"
    book.control["receipts"][req_id] = {"id": prop["id"], "revision": book.revisions[prop["id"]], "fingerprint": model.digest({"term": "CANARY"})}
    wf = transitions.create(book, {"operation": "workflow", "key": "workflow.steps", "scope": "direction", "scope_id": d1, "value": "Check", "steps": ["scope", "review"]}, "owner_entry", "active")
    # Convert DTO origin to feedback with fractional-second created_at to test GL-A16 conversion.
    dto_item = book.items[by_term["DTO"]]
    dto_item["origin"] = "feedback"
    dto_item["created_at"] = "2026-12-19T08:09:10.654321Z"
    dto_item["events"][0]["at"] = "2026-12-19T08:09:10.654321Z"
    book.note(dto_item)
    book.publish()

import json
print(json.dumps({
    "d1": d1, "d2": d2, "p1": p1, "p_dead": p_dead,
    "dto": by_term["DTO"], "sla": by_term["SLA"], "rej": r_rej,
    "rev": by_term["REV"], "brk": by_term["BRK"], "tmp": by_term["TMP"],
    "canary": prop["id"], "wf": wf["id"],
}))
"""
    raw_out = subprocess.check_output([sys.executable, "-c", script, str(vault)], cwd=p5_code, text=True)
    ids = dict(json.loads(raw_out.strip().splitlines()[-1]))
    # Break p_dead scope and tamper TMP card externally.
    storage.find_record(vault, ids["p_dead"]).unlink()
    tmp_card = vault / f"Settings/Glossary/{ids['tmp']}.md"
    tmp_card.write_text(tmp_card.read_text(encoding="utf-8") + "\nExternal edit\n", encoding="utf-8")
    return ids


class GlossaryMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.p5_code = self.tmp / "p5_code"
        self.p5_code.mkdir()
        _seed_1609ba2_archive(self.p5_code)

    def test_mixed_p5_preview_apply_idempotency_and_rollback(self) -> None:
        vault = self.tmp / "MixedVault"
        ids = _seed_mixed_p5_vault(self.p5_code, vault)
        pre_snap = _snapshot(vault)

        # 1. Preview performs 0 writes and reports statuses, valid_until advisory, conflicts, and non-glossary P5.
        prev = vault_api.glossary_migrate_v1_preview(vault)
        self.assertEqual(pre_snap, _snapshot(vault))
        self.assertEqual(prev["v1Total"], 8)
        self.assertEqual(prev["migratable"], 7)
        self.assertEqual({c["code"] for c in prev["conflicts"]}, {"changed_card", "invalid_scope"})
        self.assertTrue(any(a["code"] == "valid_until_dropped" and a["id"] == ids["sla"] for a in prev["advisories"]))
        self.assertEqual(len(prev["nonGlossaryP5"]["preferences"]), 2)
        self.assertEqual(len(prev["nonGlossaryP5"]["workflows"]), 1)
        self.assertTrue(prev["nonGlossaryP5"]["preserved"])

        # 2. Apply writes backup manifest + migrates cleanly.
        bdir = self.tmp / "backup-mixed"
        applied = vault_api.glossary_migrate_v1_apply(vault, backup_dir=bdir)
        self.assertTrue(applied["changed"])
        self.assertEqual(applied["migrated"], 7)
        self.assertTrue((bdir / "manifest.json").is_file())

        # Lookup finds DTO (active) and CANARY (proposed), not archived/broken items.
        lk = vault_api.glossary_lookup(vault, terms=["DTO", "CANARY", "SLA", "REJ", "REV", "BRK", "TMP"], direction_id=ids["d1"])
        self.assertEqual([(m["term"], m["status"]) for m in lk["matches"]], [("DTO", "active"), ("CANARY", "proposed")])
        self.assertEqual(lk["unknown"], ["SLA", "REJ", "REV", "BRK", "TMP"])

        # Rejected/revoked stay unapproved without false changed_card, and restore -> proposed (GL-A06).
        chk = vault_api.glossary_check(vault)
        issue_codes = {i["code"] for i in chk["issues"]}
        self.assertNotIn("glossary.changed_card", issue_codes)
        self.assertIn("glossary.invalid_scope", issue_codes)

        # Verify converted origin & truncated STRICT_UTC_RE timestamps on DTO.
        dto_state = json.loads((vault / f"Settings/State/preferences/glossary/{ids['dto']}.json").read_text(encoding="utf-8"))
        self.assertEqual(dto_state["origin"], "owner_entry")
        self.assertRegex(dto_state["createdAt"], STRICT_UTC_RE)
        self.assertEqual(dto_state["events"][-1]["via"], "migration")
        for ev in dto_state["events"]:
            self.assertRegex(ev["at"], STRICT_UTC_RE)

        # Restore on rejected -> proposed (never active); restore on paused SLA -> active.
        view = vault_api.glossary_owner_view(vault, {"status": "all"})
        rej_res = vault_api.glossary_owner_apply(vault, {"action": "restore", "id": ids["rej"]}, view["revision"])
        self.assertEqual(rej_res["item"]["status"], "proposed")
        sla_res = vault_api.glossary_owner_apply(vault, {"action": "restore", "id": ids["sla"]}, rej_res["revision"])
        self.assertEqual(sla_res["item"]["status"], "active")

        # Non-glossary P5 files & valid recomputed preferences/control.json seal preserved.
        self.assertEqual(len(list((vault / "Settings/Preferences").glob("*.md"))), 2)
        self.assertEqual(len(list((vault / "Settings/Workflows").glob("*.md"))), 1)
        p5_ctrl_path = vault / "Settings/State/preferences/control.json"
        p5_ctrl = dict(state_store.parse_state(vault, p5_ctrl_path, p5_ctrl_path.read_bytes(), expected_kind="preference", expected_id="control"))
        expected_seal = glossary_digest({k: v for k, v in p5_ctrl.items() if k not in {"id", "kind", "schema_version", "seal"}})
        self.assertEqual(p5_ctrl["seal"], expected_seal)
        self.assertNotIn(ids["dto"], p5_ctrl["members"])
        self.assertNotIn("11111111-1111-4111-8111-111111111111", p5_ctrl["receipts"])
        self.assertIn("22222222-2222-4222-8222-222222222222", p5_ctrl["receipts"])

        # 3. Rollback restores 100% SHA-256 byte-for-byte pre-migration state.
        rb = vault_api.glossary_migrate_v1_rollback(vault, backup_dir=bdir)
        self.assertEqual(rb["status"], "ok")
        self.assertEqual(pre_snap, _snapshot(vault))

    def test_glossary_only_vault_idempotency_and_cli_roundtrip(self) -> None:
        vault = self.tmp / "GlossaryOnlyVault"
        seed = """
import sys
from pathlib import Path
from second_brain.core import storage
from second_brain.personalization import api
root = storage.initialize(Path(sys.argv[1]))
d = storage.read_record(storage.create(root, "direction", "IT"))["id"]
for data in [
    dict(action="configure", enabled=True, learning=False, proposals=True),
    dict(action="save", operation="glossary", key="glossary.term", scope="direction", scope_id=d, term="DTO", value="Data Transfer Object"),
]:
    api.owner_apply(root, data, api.owner_preview(root, data)["revision"])
"""
        subprocess.check_call([sys.executable, "-c", seed, str(vault)], cwd=self.p5_code)
        pre_snap = _snapshot(vault)

        res_prev = run_cli(vault, "glossary", "migrate-v1", json_flag=True)
        self.assertEqual(res_prev.returncode, 0, res_prev.stderr)
        self.assertEqual(json.loads(res_prev.stdout)["migratable"], 1)
        self.assertEqual(pre_snap, _snapshot(vault))

        bdir = self.tmp / "backup-cli"
        res_apply = run_cli(vault, "glossary", "migrate-v1", "--apply", "--backup-dir", str(bdir), json_flag=True)
        self.assertEqual(res_apply.returncode, 0, res_apply.stderr)
        self.assertEqual(json.loads(res_apply.stdout)["migrated"], 1)
        self.assertFalse((vault / "Settings/State/preferences/control.json").exists())
        self.assertEqual(vault_api.glossary_check(vault)["legacyP5Count"], 0)

        # Idempotent re-run performs 0 disk writes and creates 0 duplicates.
        post_apply_snap = _snapshot(vault)
        res_again = run_cli(vault, "personalization", "glossary", "migrate-v1", "--apply", "--backup-dir", str(bdir), json_flag=True)
        self.assertEqual(res_again.returncode, 0, res_again.stderr)
        again_json = json.loads(res_again.stdout)
        self.assertFalse(again_json["changed"])
        self.assertEqual(again_json["migrated"], 0)
        self.assertEqual(again_json["alreadyV2"], 1)
        self.assertEqual(post_apply_snap, _snapshot(vault))

        # Rollback via CLI removes newly created glossary/ state dir & restores exact pre-migration bytes.
        res_rb = run_cli(vault, "glossary", "migrate-v1", "--rollback", str(bdir), json_flag=True)
        self.assertEqual(res_rb.returncode, 0, res_rb.stderr)
        self.assertFalse((vault / "Settings/State/preferences/glossary").exists())
        self.assertEqual(pre_snap, _snapshot(vault))


if __name__ == "__main__":
    unittest.main()
