"""Audit remediation tests for Wave 2 vault preview, snapshot priority, D03/D06/D12/D15."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Mapping
import unittest
from unittest.mock import patch
import uuid

from second_brain.core import storage
from second_brain.personalization import api as p_api
from second_brain.vault import api as vault_api
from second_brain.vault import context_owner_views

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


def _preview(root: Path, payload: Mapping[str, Any], *, now: str = FIXED_NOW) -> dict[str, Any]:
    rev = vault_api.context_owner_view(root, now=now)["revision"]
    return vault_api.context_owner_preview(root, dict(payload), rev, now=now)


def _apply(root: Path, payload: Mapping[str, Any], *, now: str = FIXED_NOW) -> dict[str, Any]:
    prev = _preview(root, payload, now=now)
    return vault_api.context_owner_apply(
        root,
        dict(payload),
        prev["revision"],
        reserved_ids=prev.get("reservedIds"),
        expected_target_fp=prev.get("targetFingerprint"),
        now=now,
    )


def _seed_pair(
    root: Path,
    target: Mapping[str, Any],
    *,
    title: str = "Методика",
    body: str = "Шаг 1.",
    match: str = "always",
    condition: str | None = None,
    group: str | None = None,
    coverage: str = "self",
    operations: list[str] | None = None,
    purpose: str = "owner",
    order: int = 100,
) -> tuple[str, str]:
    binding: dict[str, Any] = {
        "target": dict(target),
        "coverage": coverage,
        "operations": operations or ["analyze"],
        "purpose": purpose,
        "match": match,
        "order": order,
    }
    if condition is not None:
        binding["condition"] = condition
    if group is not None:
        binding["group"] = group
    res = _apply(root, {"action": "save_pair", "skill": {"title": title, "body": body}, "binding": binding})
    by_kind = {entry["kind"]: entry["id"] for entry in res["affected"]}
    return str(by_kind["context_skill"]), str(by_kind["context_binding"])


def _seed_proposal(root: Path, change: Mapping[str, Any]) -> str:
    prev = vault_api.context_preview(root, {"audience": "owner", "change": dict(change)}, now=FIXED_NOW)
    out = vault_api.context_propose(
        root,
        {"audience": "owner", "change": dict(change), "revision": prev["revision"], "requestId": str(uuid.uuid4())},
        now=FIXED_NOW,
    )
    return str(out["proposalId"])


class ContextSkillsAuditPreviewTests(unittest.TestCase):
    def test_d01_snapshot_card_prioritizes_approved_snapshot_over_inspected(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sa, ba = _seed_pair(root, fx["targets"]["P"], title="Skill A", body="Approved body A")
            sb, _ = _seed_pair(root, fx["targets"]["Q"], title="Skill B", body="Approved body B")

            bind_md = root / f"Settings/Workflows/Context/Bindings/{ba}.md"
            bind_md.write_text(bind_md.read_text(encoding="utf-8").replace(sa, sb), encoding="utf-8")

            book = p_api.load_context_book(root, now=FIXED_NOW)
            self.assertNotIn(ba, book.cards)
            self.assertIn(ba, book.inspected)
            snap = context_owner_views.snapshot_card(book, ba, kind="context_binding")
            self.assertIsNotNone(snap)
            self.assertEqual(snap["skillId"], sa)  # type: ignore[index]

            _apply(root, {"action": "revoke", "id": ba})
            book_revoked = p_api.load_context_book(root, now=FIXED_NOW)
            self.assertNotIn(ba, book_revoked.cards)
            self.assertIn(ba, book_revoked.inspected)
            snap_revoked = context_owner_views.snapshot_card(book_revoked, ba, kind="context_binding")
            self.assertIsNotNone(snap_revoked)
            self.assertEqual(snap_revoked["skillId"], sa)  # type: ignore[index]

    def test_d03_preview_forget_plan_includes_anonymized_and_broken_scope_snapshots(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, bid_forked = _seed_pair(root, fx["targets"]["Perf"], title="Orig", body="Orig body")
            for idx in range(3):
                _apply(root, {
                    "action": "save_binding",
                    "binding": {
                        "id": bid_forked, "skillId": sid, "target": fx["targets"]["Perf"],
                        "operations": ["analyze"], "match": "always", "order": 10 + idx,
                    },
                })
            _apply(root, {"action": "fork", "id": bid_forked, "skill": {"title": "Forked", "body": "Fork body"}})

            # Second binding still pointing to sid, plus a proposal referencing sid, plus brokenScope
            res_b2 = _apply(root, {
                "action": "save_binding",
                "binding": {"skillId": sid, "target": fx["targets"]["P"], "operations": ["analyze"], "match": "always"},
            })
            bid_broken = str(res_b2["affected"][0]["id"])
            s_rev = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["revision"]
            pid = _seed_proposal(root, {
                "action": "save_skill",
                "skill": {"id": sid, "revision": s_rev, "title": "Orig", "body": "Proposed update"},
            })
            p_rev = vault_api.Workspace(root).get_record(fx["ids"]["P"])["revision"]
            vault_api.delete_record(root, fx["ids"]["P"], p_rev, force=True)

            prev = _preview(root, {"action": "forget", "id": sid})
            fp = prev["before"]["forgetPlan"]
            self.assertEqual(set(fp["deleteIds"]), {sid, bid_broken, pid})
            self.assertEqual(fp["ids"], fp["deleteIds"])
            self.assertEqual(fp["bindingsCount"], 1)
            self.assertEqual(fp["proposalsCount"], 1)
            self.assertEqual(fp["anonymizedBindings"], [bid_forked])
            self.assertEqual(fp["anonymizedBindingsCount"], 1)
            self.assertEqual(
                fp["deletedSnapshots"],
                sorted(
                    [
                        {"id": bid_broken, "kind": "context_binding", "versions": [1]},
                        {"id": sid, "kind": "context_skill", "versions": [1]},
                    ],
                    key=lambda row: str(row["id"]),
                ),
            )
            self.assertEqual(fp["anonymizedSnapshots"], [{
                "id": bid_forked,
                "kind": "context_binding",
                "target": fx["targets"]["Perf"],
                "currentVersion": 5,
                "versions": [1, 2, 3, 4],
            }])
            # 1 (sid) + 1 (bid_broken) + 4 (anonymized v1..v4) = 6
            self.assertEqual(fp["versionsCount"], 6)
            self.assertEqual(prev["targetTitles"][f"direction:{fx['ids']['Perf']}"], "Парфюмерия")

    def test_d06_comparison_full_untruncated_across_all_required_actions(self) -> None:
        long_tail = "UNTRUNCATED_BODY_END_MARKER"
        long_body_1 = ("Строка методики 1. " * 25) + long_tail + "_V1"
        long_body_2 = ("Обновлённая методика 2. " * 25) + long_tail + "_V2"
        long_body_3 = ("Правка предложения 3. " * 25) + long_tail + "_V3"

        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]

            # 1. save_pair
            p_pair = _preview(root, {
                "action": "save_pair",
                "skill": {"title": "Пара", "body": long_body_1},
                "binding": {
                    "target": fx["targets"]["P"], "coverage": "subtree", "operations": ["analyze", "prepare"],
                    "purpose": "deliverable", "match": "when", "condition": "Когда выпуск", "group": "rel", "order": 42,
                },
            })
            cmp_pair = p_pair["comparison"]
            self.assertIsNone(cmp_pair["beforeSkill"])
            self.assertIsNone(cmp_pair["beforeBinding"])
            self.assertIn(long_tail + "_V1", cmp_pair["afterSkill"]["body"])
            self.assertEqual(cmp_pair["afterBinding"]["operations"], ["analyze", "prepare"])
            self.assertEqual(cmp_pair["afterBinding"]["purpose"], "deliverable")
            self.assertEqual(cmp_pair["afterBinding"]["group"], "rel")
            self.assertEqual(cmp_pair["afterBinding"]["order"], 42)
            applied_pair = _apply(root, {
                "action": "save_pair",
                "skill": {"title": "Пара", "body": long_body_1},
                "binding": {
                    "target": fx["targets"]["P"], "coverage": "subtree", "operations": ["analyze", "prepare"],
                    "purpose": "deliverable", "match": "when", "condition": "Когда выпуск", "group": "rel", "order": 42,
                },
            })
            ids_pair = {e["kind"]: e["id"] for e in applied_pair["affected"]}
            sid, bid = str(ids_pair["context_skill"]), str(ids_pair["context_binding"])

            # 2. save_skill (create & update)
            p_sk_new = _preview(root, {"action": "save_skill", "skill": {"title": "Отдельный", "body": long_body_1}})
            self.assertIsNone(p_sk_new["comparison"]["beforeSkill"])
            self.assertIn(long_tail + "_V1", p_sk_new["comparison"]["afterSkill"]["body"])
            p_sk_upd = _preview(root, {"action": "save_skill", "skill": {"id": sid, "title": "Пара+", "body": long_body_2}})
            self.assertIn(long_tail + "_V1", p_sk_upd["comparison"]["beforeSkill"]["body"])
            self.assertIn(long_tail + "_V2", p_sk_upd["comparison"]["afterSkill"]["body"])
            self.assertEqual(p_sk_upd["comparison"]["afterSkill"]["version"], 2)
            _apply(root, {"action": "save_skill", "skill": {"id": sid, "title": "Пара+", "body": long_body_2}})

            # 3. save_binding (create & update)
            p_bd_new = _preview(root, {
                "action": "save_binding",
                "binding": {"skillId": sid, "target": fx["targets"]["Q"], "operations": ["answer"], "match": "always", "order": 11},
            })
            self.assertIsNone(p_bd_new["comparison"]["beforeBinding"])
            self.assertEqual(p_bd_new["comparison"]["afterBinding"]["operations"], ["answer"])
            self.assertEqual(p_bd_new["comparison"]["afterBinding"]["order"], 11)
            p_bd_upd = _preview(root, {
                "action": "save_binding",
                "binding": {
                    "id": bid, "skillId": sid, "target": fx["targets"]["P"], "coverage": "self",
                    "operations": ["report"], "purpose": "owner", "match": "always", "order": 99,
                },
            })
            self.assertEqual(p_bd_upd["comparison"]["beforeBinding"]["purpose"], "deliverable")
            self.assertEqual(p_bd_upd["comparison"]["afterBinding"]["purpose"], "owner")
            self.assertEqual(p_bd_upd["comparison"]["afterBinding"]["operations"], ["report"])

            # 4 & 5. accept (direct) and accept_edit (with change)
            s_rev = vault_api.context_owner_detail(root, sid, now=FIXED_NOW)["revision"]
            pid = _seed_proposal(root, {
                "action": "save_skill",
                "skill": {"id": sid, "revision": s_rev, "title": "Пара+", "body": long_body_3},
            })
            p_acc = _preview(root, {"action": "accept", "id": pid})
            self.assertIn(long_tail + "_V2", p_acc["comparison"]["beforeSkill"]["body"])
            self.assertIn(long_tail + "_V3", p_acc["comparison"]["afterSkill"]["body"])
            p_acc_ed = _preview(root, {
                "action": "accept", "id": pid,
                "change": {"action": "save_skill", "skill": {"id": sid, "revision": s_rev, "title": "Пара Эдит", "body": long_body_1}},
            })
            self.assertIn(long_tail + "_V1", p_acc_ed["comparison"]["afterSkill"]["body"])
            self.assertEqual(p_acc_ed["comparison"]["afterSkill"]["title"], "Пара Эдит")

            # 6. fork
            p_fork = _preview(root, {"action": "fork", "id": bid, "skill": {"title": "Копия", "body": long_body_3}})
            self.assertIn(long_tail + "_V2", p_fork["comparison"]["beforeSkill"]["body"])
            self.assertIn(long_tail + "_V3", p_fork["comparison"]["afterSkill"]["body"])
            self.assertEqual(p_fork["comparison"]["beforeBinding"]["skillId"], sid)
            self.assertNotEqual(p_fork["comparison"]["afterBinding"]["skillId"], sid)

            # 7. restore
            p_rest = _preview(root, {"action": "restore", "id": sid, "version": 1})
            self.assertIn(long_tail + "_V2", p_rest["comparison"]["beforeSkill"]["body"])
            self.assertIn(long_tail + "_V1", p_rest["comparison"]["afterSkill"]["body"])
            self.assertEqual(p_rest["comparison"]["afterSkill"]["version"], 3)

            # 8. reconcile (accept_edit & return_approved)
            sk_md = root / f"Settings/Workflows/Context/Skills/{sid}.md"
            sk_md.write_text(sk_md.read_text(encoding="utf-8").replace(long_tail + "_V2", long_tail + "_EXT"), encoding="utf-8")
            p_rec_acc = _preview(root, {"action": "reconcile", "id": sid, "mode": "accept_edit"})
            self.assertIn(long_tail + "_V2", p_rec_acc["comparison"]["beforeSkill"]["body"])
            self.assertIn(long_tail + "_EXT", p_rec_acc["comparison"]["afterSkill"]["body"])
            p_rec_ret = _preview(root, {"action": "reconcile", "id": sid, "mode": "return_approved"})
            self.assertIn(long_tail + "_V2", p_rec_ret["comparison"]["beforeSkill"]["body"])
            self.assertIn(long_tail + "_V2", p_rec_ret["comparison"]["afterSkill"]["body"])

    def test_d12_honest_changed_flag_in_preview_and_apply(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            sid, bid = _seed_pair(root, fx["targets"]["P"], title="Стаб", body="Тело 1.")

            # Identical save_skill -> changed=False
            sk_noop_payload = {"action": "save_skill", "skill": {"id": sid, "title": "Стаб", "body": "Тело 1."}}
            self.assertFalse(_preview(root, sk_noop_payload)["result"]["changed"])
            sk_noop = _apply(root, sk_noop_payload)
            self.assertFalse(sk_noop["changed"])
            self.assertEqual(sk_noop["affected"][0]["version"], 1)

            # Identical save_binding -> changed=False
            bd_noop_payload = {
                "action": "save_binding",
                "binding": {"id": bid, "skillId": sid, "target": fx["targets"]["P"], "operations": ["analyze"], "match": "always"},
            }
            self.assertFalse(_preview(root, bd_noop_payload)["result"]["changed"])
            bd_noop = _apply(root, bd_noop_payload)
            self.assertFalse(bd_noop["changed"])
            self.assertEqual(bd_noop["affected"][0]["version"], 1)

            # Real edit -> changed=True
            sk_edit_payload = {"action": "save_skill", "skill": {"id": sid, "title": "Стаб", "body": "Тело 2."}}
            self.assertTrue(_preview(root, sk_edit_payload)["result"]["changed"])
            self.assertTrue(_apply(root, sk_edit_payload)["changed"])

            # Restore -> changed=True; Reconcile -> changed=True
            self.assertTrue(_preview(root, {"action": "restore", "id": sid, "version": 1})["result"]["changed"])
            self.assertTrue(_apply(root, {"action": "restore", "id": sid, "version": 1})["changed"])

            sk_md = root / f"Settings/Workflows/Context/Skills/{sid}.md"
            sk_md.write_text(sk_md.read_text(encoding="utf-8").replace("Тело 1.", "Тело внешнее."), encoding="utf-8")
            self.assertTrue(_preview(root, {"action": "reconcile", "id": sid, "mode": "accept_edit"})["result"]["changed"])
            self.assertTrue(_apply(root, {"action": "reconcile", "id": sid, "mode": "accept_edit"})["changed"])

    def test_d15_broader_rules_include_match_and_collect_on_binding_forget(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            # Two ancestor subtree rules on IT sharing explicit group "audit-grp": one "always", one "when"
            s_anc1, b_anc_always = _seed_pair(
                root, fx["targets"]["IT"], title="Anc Always", body="Always body",
                coverage="subtree", operations=["analyze"], match="always", group="audit-grp", order=10,
            )
            s_anc2, b_anc_when = _seed_pair(
                root, fx["targets"]["IT"], title="Anc When", body="When body",
                coverage="subtree", operations=["analyze"], match="when", condition="При аудите", group="audit-grp", order=20,
            )
            # Child binding on P in the same group
            _, b_child = _seed_pair(
                root, fx["targets"]["P"], title="Child P", body="Child body",
                coverage="self", operations=["analyze"], match="always", group="audit-grp", order=30,
            )

            # save_binding preview reports broaderRules with exact match="always" | "when"
            p_save = _preview(root, {
                "action": "save_binding",
                "binding": {
                    "skillId": s_anc1, "target": fx["targets"]["P"], "coverage": "self",
                    "operations": ["analyze"], "match": "always", "group": "audit-grp",
                },
            })
            by_id = {row["id"]: row for row in p_save["before"]["broaderRules"]}
            self.assertEqual(set(by_id), {b_anc_always, b_anc_when})
            self.assertEqual(by_id[b_anc_always]["match"], "always")
            self.assertEqual(by_id[b_anc_when]["match"], "when")

            # Tamper working file of b_child (changing group) -> forget preview MUST still find broaderRules from approved snapshot
            child_md = root / f"Settings/Workflows/Context/Bindings/{b_child}.md"
            child_md.write_text(child_md.read_text(encoding="utf-8").replace("audit-grp", "other-grp"), encoding="utf-8")
            p_forget = _preview(root, {"action": "forget", "id": b_child})
            forget_by_id = {row["id"]: row for row in p_forget["before"]["broaderRules"]}
            self.assertEqual(set(forget_by_id), {b_anc_always, b_anc_when})
            self.assertEqual(forget_by_id[b_anc_always]["match"], "always")
            self.assertEqual(forget_by_id[b_anc_when]["match"], "when")
            _ = s_anc2


if __name__ == "__main__":
    unittest.main()
