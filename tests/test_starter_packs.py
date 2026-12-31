"""Unit, CLI, and integration tests for opt-in Layer B Starter Packs."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import patch
import uuid

from second_brain.personalization import api as p_api
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli
    from .context_skills_fixture import FIXED_NOW, build_context_skills_vault
else:
    from cli_test_helpers import run_cli
    from context_skills_fixture import FIXED_NOW, build_context_skills_vault

ROOT = Path(__file__).resolve().parents[1]

_EXPECTED_SKILLS: list[tuple[str, str, str, list[str], int, int]] = [
    ("dev-workflow", "dev-planning", "Plan-First Engineering Decomposition", ["create", "prepare"], 114, 1010),
    ("dev-workflow", "dev-review", "Independent Challenger Review", ["analyze"], 109, 1236),
    ("dev-workflow", "dev-contract", "Safe Contract & Schema Evolution", ["change", "prepare"], 112, 1045),
    ("sre-incidents", "sre-investigation", "Evidence-Based Incident Investigation", ["analyze"], 115, 1048),
    ("sre-incidents", "sre-memory", "Memory Growth & OOM Diagnostics (M1-M6)", ["analyze"], 99, 1129),
    ("languages", "lang-python", "Python: Production Safety & Anti-Patterns", ["analyze", "change", "prepare"], 97, 1106),
    ("languages", "lang-ts-js", "TypeScript / JS: Strict Types & Async Safety", ["analyze", "change", "prepare"], 103, 1142),
    ("languages", "lang-go", "Go: Concurrency, Errors & Resource Lifecycles", ["analyze", "change", "prepare"], 94, 1042),
    ("languages", "lang-rust", "Rust: Ownership, Panics & Async Boundaries", ["analyze", "change", "prepare"], 95, 1104),
    ("languages", "lang-jvm", "Java / Kotlin: Null Safety, Coroutines & Resources", ["analyze", "change", "prepare"], 109, 1127),
    ("languages", "lang-sql", "SQL / PostgreSQL: Safe Migrations, Indexes & Locks", ["analyze", "change", "prepare"], 92, 1118),
]


def _fixed_clock(moment_utc: str) -> type[datetime]:
    moment = datetime.strptime(moment_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> _Clock:
            dt = moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)
            return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)

    return _Clock


class StarterPacksTests(unittest.TestCase):
    def setUp(self) -> None:
        self._clock_patch = patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW))
        self._clock_patch.start()
        self.addCleanup(self._clock_patch.stop)

    def test_registry_exact_verbatim_specs_validation_and_zero_autoinstall(self) -> None:
        ru_packs = p_api.list_starter_packs(language="ru")
        en_packs = p_api.list_starter_packs(language="en")
        self.assertEqual([p["id"] for p in ru_packs], ["dev-workflow", "sre-incidents", "languages"])
        self.assertNotEqual(ru_packs[0]["title"], en_packs[0]["title"])
        skills = [s for p in en_packs for s in p["skills"]]
        self.assertEqual(len(skills), 11)

        for skill, (pack_id, sid, title, ops, cond_len, body_bytes) in zip(skills, _EXPECTED_SKILLS):
            self.assertEqual(skill["packId"], pack_id)
            self.assertEqual(skill["id"], sid)
            self.assertEqual(skill["title"], title)
            self.assertEqual(skill["group"], sid)
            self.assertEqual(skill["operations"], ops)
            self.assertEqual(skill["coverage"], "subtree")
            self.assertEqual(skill["purpose"], "owner")
            self.assertEqual(skill["match"], "when")
            self.assertEqual(len(skill["condition"]), cond_len)
            self.assertFalse(skill["body"].endswith("\n"))
            self.assertEqual(len(skill["body"].encode("utf-8")), body_bytes)
            self.assertEqual(skill["bodyBytes"], body_bytes)
            p_api.validate_title(skill["title"])
            p_api.validate_group(skill["group"])
            p_api.validate_condition(skill["condition"])
            p_api.validate_body(skill["body"])
            p_api.validate_operations(skill["operations"], require_sorted=True)

        changes = p_api.build_starter_pack_changes(skills, target={"kind": "vault"}, coverage="subtree")
        self.assertEqual(len(changes), 11)
        for ch in changes:
            norm = p_api.validate_proposal_change(ch)
            self.assertEqual(norm["action"], "save_pair")

        with self.assertRaises(ValueError):
            p_api.get_starter_pack_skills(pack_id=None, skill_ids=None)
        with self.assertRaises(ValueError):
            p_api.get_starter_pack_skills(pack_id="dev-workflow", skill_ids=["dev-planning"])
        with self.assertRaises(ValueError):
            p_api.get_starter_pack_skills(pack_id="unknown")
        with self.assertRaises(ValueError):
            p_api.get_starter_pack_skills(skill_ids=["dev-planning", "dev-planning"])

        with TemporaryDirectory() as tmp:
            vault = Path(tmp) / "fresh"
            vault.mkdir()
            init_res = run_cli(vault, "init", json_flag=True)
            self.assertEqual(init_res.returncode, 0, init_res.stderr)
            self.assertEqual(vault_api.context_starter_packs(vault)["totalSkills"], 11)
            self.assertEqual(vault_api.context_owner_view(vault)["total"], 0)
            self.assertFalse((vault / "Settings/Workflows/Context").exists())

    def test_cli_packs_list_preview_propose_disabled_and_atomic_queue_full(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, targets = fx["root"], fx["targets"]

            # 1. packs list creates zero files in Context/
            res_list = run_cli(root, "personalization", "context", "packs", "list", "--lang", "en", json_flag=True)
            self.assertEqual(res_list.returncode, 0, res_list.stderr)
            catalog = json.loads(res_list.stdout)
            self.assertEqual((catalog["totalPacks"], catalog["totalSkills"]), (3, 11))
            self.assertFalse((root / "Settings/Workflows/Context").exists())

            # 2. Mutually exclusive --pack and --skills enforced by argparse
            proc_both = subprocess.run(
                [
                    sys.executable, "-m", "second_brain", "--vault", str(root), "--json",
                    "personalization", "context", "packs", "preview",
                    "--target-kind", "project", "--target-id", fx["ids"]["P"],
                    "--pack", "dev-workflow", "--skills", "dev-planning",
                ],
                cwd=ROOT, capture_output=True, text=True, timeout=15, encoding="utf-8",
            )
            self.assertNotEqual(proc_both.returncode, 0)

            # 3. Preview works on project, direction, vault, source, and report_template
            prev_p = run_cli(
                root, "personalization", "context", "packs", "preview",
                "--target-kind", "project", "--target-id", fx["ids"]["P"], "--pack", "dev-workflow", json_flag=True,
            )
            self.assertEqual(prev_p.returncode, 0, prev_p.stderr)
            prev_data = json.loads(prev_p.stdout)
            self.assertEqual((prev_data["status"], prev_data["needed"], prev_data["fitsQueue"]), ("preview", 3, True))
            self.assertEqual(prev_data["maxOpenProposals"], 20)
            self.assertFalse((root / "Settings/Workflows/Context").exists())

            prev_src = run_cli(
                root, "personalization", "context", "packs", "preview",
                "--target-kind", "source", "--target-id", fx["ids"]["Green"],
                "--source-key", "metrics", "--coverage", "self", "--skills", "sre-investigation", json_flag=True,
            )
            self.assertEqual(prev_src.returncode, 0, prev_src.stderr)
            self.assertEqual(json.loads(prev_src.stdout)["bindings"][0]["coverage"], "self")

            prev_tpl = run_cli(
                root, "personalization", "context", "packs", "preview",
                "--target-kind", "report_template", "--target-id", "project-status",
                "--template-version", "1", "--skills", "dev-contract", json_flag=True,
            )
            self.assertEqual(prev_tpl.returncode, 0, prev_tpl.stderr)
            self.assertEqual(json.loads(prev_tpl.stdout)["target"]["kind"], "report_template")

            # 4. Propose creates pending proposals only (no self-approval) and deduplicates on preview
            prop_res = run_cli(
                root, "personalization", "context", "packs", "propose",
                "--target-kind", "project", "--target-id", fx["ids"]["P"], "--pack", "dev-workflow", json_flag=True,
            )
            self.assertEqual(prop_res.returncode, 0, prop_res.stderr)
            prop_data = json.loads(prop_res.stdout)
            self.assertEqual((prop_data["status"], prop_data["createdCount"], prop_data["openProposals"]), ("proposed", 3, 3))
            self.assertEqual(vault_api.context_candidates(root, {
                "target": targets["P"], "operation": "analyze", "audience": "owner", "purpose": "owner",
            })["candidates"], [])

            prev_dedup = json.loads(run_cli(
                root, "personalization", "context", "packs", "preview",
                "--target-kind", "project", "--target-id", fx["ids"]["P"], "--pack", "dev-workflow", json_flag=True,
            ).stdout)
            self.assertEqual(prev_dedup["needed"], 0)

            # 5. Disabled control state returns {"status": "disabled"} without writing files
            rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            vault_api.context_owner_apply(root, {"action": "configure", "enabled": True, "proposals": False}, rev, now=FIXED_NOW)
            dis_res = run_cli(
                root, "personalization", "context", "packs", "propose",
                "--target-kind", "vault", "--skills", "sre-memory", json_flag=True,
            )
            self.assertEqual(dis_res.returncode, 0, dis_res.stderr)
            self.assertEqual(json.loads(dis_res.stdout), {"status": "disabled"})

            rev2 = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            vault_api.context_owner_apply(root, {"action": "configure", "enabled": True, "proposals": True}, rev2, now=FIXED_NOW)

            # 6. Seed 15 more proposals -> 18 open total. Proposing 3-skill pack must fail atomically with 0 partial writes!
            for idx in range(15):
                chg = {
                    "action": "save_pair",
                    "skill": {"title": f"Seed {idx}", "body": f"Body {idx}."},
                    "binding": {"target": targets["Q"], "coverage": "self", "operations": ["analyze"], "match": "always"},
                }
                prev_one = vault_api.context_preview(root, {"audience": "owner", "change": chg}, now=FIXED_NOW)
                vault_api.context_propose(root, {
                    "audience": "owner", "change": chg, "revision": prev_one["revision"], "requestId": str(uuid.uuid4()),
                }, now=FIXED_NOW)

            before_files = sorted(p.name for p in (root / "Settings/Workflows/Context/Proposals").glob("*.md"))
            self.assertEqual(len(before_files), 18)

            overflow = run_cli(
                root, "personalization", "context", "packs", "propose",
                "--target-kind", "project", "--target-id", fx["ids"]["Q"], "--pack", "dev-workflow", json_flag=True,
            )
            self.assertNotEqual(overflow.returncode, 0)
            self.assertIn("queue_full", overflow.stderr)
            self.assertIn("#personalization?section=context", overflow.stderr)
            after_files = sorted(p.name for p in (root / "Settings/Workflows/Context/Proposals").glob("*.md"))
            self.assertEqual(after_files, before_files)

            # Exactly 2 remaining slots fit sre-incidents (2 skills)
            exact_fit = run_cli(
                root, "personalization", "context", "packs", "propose",
                "--target-kind", "project", "--target-id", fx["ids"]["Q"], "--pack", "sre-incidents", json_flag=True,
            )
            self.assertEqual(exact_fit.returncode, 0, exact_fit.stderr)
            self.assertEqual(json.loads(exact_fit.stdout)["openProposals"], 20)

    def test_save_pack_owner_apply_bypasses_proposal_cap_and_preserves_toctou(self) -> None:
        with TemporaryDirectory() as tmp:
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, targets = fx["root"], fx["targets"]

            # Fill proposal queue to 20/20
            for idx in range(20):
                chg = {
                    "action": "save_pair",
                    "skill": {"title": f"Queued {idx}", "body": f"Body {idx}."},
                    "binding": {"target": targets["Q"], "coverage": "self", "operations": ["analyze"], "match": "always"},
                }
                prev_one = vault_api.context_preview(root, {"audience": "owner", "change": chg}, now=FIXED_NOW)
                vault_api.context_propose(root, {
                    "audience": "owner", "change": chg, "revision": prev_one["revision"], "requestId": str(uuid.uuid4()),
                }, now=FIXED_NOW)

            # Install all 11 starter skills on IT direction in one save_pack transaction
            all_skills = [s for p in p_api.list_starter_packs() for s in p["skills"]]
            pack_payload = {
                "action": "save_pack",
                "items": [
                    {
                        "skill": {"title": s["title"], "body": s["body"]},
                        "binding": {
                            "target": targets["IT"], "coverage": "subtree",
                            "operations": s["operations"], "purpose": "owner",
                            "match": "when", "condition": s["condition"], "group": s["group"],
                        },
                    }
                    for s in all_skills
                ],
            }
            rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            prev = vault_api.context_owner_preview(root, pack_payload, rev, now=FIXED_NOW)
            self.assertTrue(prev["firstApproval"])
            self.assertEqual(len(prev["reservedIds"]), 22)
            applied = vault_api.context_owner_apply(
                root, pack_payload, rev,
                reserved_ids=prev["reservedIds"],
                expected_target_fp=prev["targetFingerprint"],
                now=FIXED_NOW,
            )
            self.assertEqual(len(applied["affected"]), 22)
            self.assertEqual(vault_api.context_check(root)["status"], "ok")

            # Verify Co-activation budget on inherited project P for analyze with Python + SRE
            all_cands: list[dict[str, Any]] = []
            offset = 0
            cand_rev = ""
            while True:
                q: dict[str, Any] = {
                    "target": targets["P"], "operation": "analyze", "audience": "owner", "purpose": "owner",
                }
                if offset > 0:
                    q["offset"] = offset
                    q["revision"] = cand_rev
                cands = vault_api.context_candidates(root, q, now=FIXED_NOW)
                self.assertEqual(cands["status"], "ok")
                cand_rev = cands["revision"]
                all_cands.extend(cands["candidates"])
                if cands.get("nextOffset") is None:
                    break
                offset = int(cands["nextOffset"])
            votes = {
                c["bindingId"]: ("yes" if c["group"] in ("dev-review", "sre-investigation", "sre-memory", "lang-python") else "no")
                for c in all_cands
            }
            resolved = vault_api.context_resolve(root, {
                "target": targets["P"], "operation": "analyze", "audience": "owner", "purpose": "owner",
                "revision": cand_rev, "votes": votes,
            }, now=FIXED_NOW)
            self.assertEqual(resolved["status"], "ok")
            self.assertEqual(len(resolved["selected"]), 4)

            # TOCTOU: moving P between preview and apply fails with stale_revision
            from second_brain.core import storage

            rev2 = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            one_item_payload = {
                "action": "save_pack",
                "items": [{
                    "skill": {"title": "TOCTOU skill", "body": "Body."},
                    "binding": {"target": targets["P"], "coverage": "self", "operations": ["analyze"], "match": "always"},
                }],
            }
            prev_p = vault_api.context_owner_preview(root, one_item_payload, rev2, now=FIXED_NOW)
            rec_p = storage.read_record(storage.find_record(root, fx["ids"]["P"]))
            storage.edit(root, fx["ids"]["P"], rec_p["revision"], {"direction": fx["ids"]["Home"]})
            with self.assertRaisesRegex(ValueError, "stale_revision"):
                vault_api.context_owner_apply(
                    root, one_item_payload, rev2,
                    reserved_ids=prev_p["reservedIds"],
                    expected_target_fp=prev_p["targetFingerprint"],
                    now=FIXED_NOW,
                )


if __name__ == "__main__":
    unittest.main()
