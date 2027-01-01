"""CS3.C black-box selection tests: 22 reference cases, 16 target kinds, filters, UTC boundaries & tamper isolation."""

from __future__ import annotations

from datetime import datetime, timezone
import inspect
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Mapping
import unittest
from unittest.mock import patch

from second_brain.core import storage
from second_brain.planning import api as planning_api
from second_brain.reports import api as reports_api
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli_json
    from .context_skills_fixture import (
        BINDING_UUIDS,
        FIXED_NOW,
        SKILL_UUIDS,
        build_context_skills_vault,
        build_dual_colliding_vaults,
    )
else:
    from cli_test_helpers import run_cli_json
    from context_skills_fixture import (
        BINDING_UUIDS,
        FIXED_NOW,
        SKILL_UUIDS,
        build_context_skills_vault,
        build_dual_colliding_vaults,
    )

CASES_PATH = Path(__file__).resolve().parents[1] / "docs/context-skills-cases.json"
UUID_TO_BINDING = {uid: key for key, uid in BINDING_UUIDS.items()}
UUID_TO_SKILL = {uid: key for key, uid in SKILL_UUIDS.items()}


def _fixed_clock(moment_utc: str) -> type[datetime]:
    moment = datetime.strptime(moment_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> _Clock:
            dt = moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)
            return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)

    return _Clock


def _call_vault(fn: Any, root: Path, payload: Mapping[str, Any], *, now: str | None = None) -> dict[str, Any]:
    sig = inspect.signature(fn)
    kwargs: dict[str, Any] = {}
    if "now" in sig.parameters and now is not None:
        kwargs["now"] = now
    params = [
        p for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    if len(params) >= 3 and "revision" in payload:
        query = {k: v for k, v in payload.items() if k not in ("revision", "votes")}
        return fn(root, query, payload["revision"], payload.get("votes", {}), **kwargs)  # type: ignore[no-any-return]
    return fn(root, payload, **kwargs)  # type: ignore[no-any-return]


def _apply(
    root: Path,
    payload: Mapping[str, Any],
    *,
    reserved_ids: Mapping[str, str] | None = None,
    now: str = FIXED_NOW,
) -> dict[str, Any]:
    rev = vault_api.context_owner_view(root, now=now)["revision"]
    return vault_api.context_owner_apply(root, payload, rev, reserved_ids=reserved_ids, now=now)


def _seed_skill(
    root: Path,
    *,
    title: str,
    body: str,
    skill_id: str | None = None,
    now: str = FIXED_NOW,
) -> str:
    reserved = {"skillId": skill_id} if skill_id else None
    res = _apply(root, {"action": "save_skill", "skill": {"title": title, "body": body}}, reserved_ids=reserved, now=now)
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
    valid_until: str | None = None,
    binding_id: str | None = None,
    now: str = FIXED_NOW,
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
    if valid_until is not None:
        bd["validUntil"] = valid_until
    reserved = {"bindingId": binding_id} if binding_id else None
    res = _apply(root, {"action": "save_binding", "binding": bd}, reserved_ids=reserved, now=now)
    return str(res["affected"][0]["id"])


def _seed_cases_bindings(root: Path, fx: Mapping[str, Any], cases_data: Mapping[str, Any]) -> dict[str, str]:
    skill_bodies: dict[str, str] = {}
    for skill_name, skill_uuid in SKILL_UUIDS.items():
        body = f"Body for situational skill {skill_name}."
        skill_bodies[skill_name] = body
        _seed_skill(root, title=f"Skill {skill_name}", body=body, skill_id=skill_uuid)

    for b_key, spec in cases_data["bindings"].items():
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
    return skill_bodies


def _cli_context(root: Path, action: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    return run_cli_json(root, "personalization", "context", action, "--stdin", data=payload, json_flag=True)


class ContextSkillsSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cases_data = json.loads(CASES_PATH.read_text(encoding="utf-8"))

    def _assert_no_body_leak(self, data: Mapping[str, Any], bodies: Mapping[str, str]) -> None:
        dumped = json.dumps(data, ensure_ascii=False)
        for cand in data.get("candidates", []):
            self.assertNotIn("body", cand)
        for body in bodies.values():
            self.assertNotIn(body, dumped)

    def _check_case(
        self,
        root: Path,
        fx: Mapping[str, Any],
        case: Mapping[str, Any],
        skill_bodies: Mapping[str, str],
    ) -> None:
        query = {
            "target": fx["targets"][case["target"]],
            "operation": case["operation"],
            "audience": "owner",
            "purpose": case["purpose"],
        }
        cand_api = _call_vault(vault_api.context_candidates, root, query, now=FIXED_NOW)
        cand_cli = _cli_context(root, "candidates", query)
        self.assertEqual(cand_api, cand_cli)
        self._assert_no_body_leak(cand_api, skill_bodies)

        expected_chain = [fx["targets"][node] for node in self.cases_data["targets"][case["target"]]]
        self.assertEqual(cand_api["chain"], expected_chain)
        actual_cand_keys = [UUID_TO_BINDING[c["bindingId"]] for c in cand_api["candidates"]]
        self.assertEqual(actual_cand_keys, case["expect"]["candidates"])
        self.assertEqual(cand_api["total"], len(case["expect"]["candidates"]))
        self.assertEqual(cand_api["status"], "ok" if case["expect"]["candidates"] else "none")

        votes = {BINDING_UUIDS[b_key]: vote for b_key, vote in case["votes"].items()}
        resolve_payload = {**query, "revision": cand_api["revision"], "votes": votes}
        res_api = _call_vault(vault_api.context_resolve, root, resolve_payload, now=FIXED_NOW)
        res_cli = _cli_context(root, "resolve", resolve_payload)
        self.assertEqual(res_api, res_cli)

        expect = case["expect"]
        self.assertEqual(res_api["status"], expect["status"])
        self.assertEqual([UUID_TO_SKILL[s["skillId"]] for s in res_api["selected"]], expect["selected"])
        for entry in res_api["selected"]:
            s_name = UUID_TO_SKILL[entry["skillId"]]
            self.assertEqual(entry["body"], skill_bodies[s_name])
            self.assertIn(entry["reason"], ("always", "condition_met"))

        ver_cli = _cli_context(root, "verify", resolve_payload)
        if hasattr(vault_api, "context_verify"):
            self.assertEqual(_call_vault(vault_api.context_verify, root, resolve_payload, now=FIXED_NOW), ver_cli)
        self.assertEqual(ver_cli["status"], res_api["status"])
        self.assertEqual(ver_cli["revision"], res_api["revision"])
        self.assertEqual(ver_cli["omitted"], res_api["omitted"])
        self.assertEqual(
            ver_cli["selected"],
            [{"skillId": s["skillId"], "version": s["version"], "bindingId": s["bindingId"]} for s in res_api["selected"]],
        )
        for item in ver_cli["selected"]:
            self.assertNotIn("body", item)

        omitted_by_key = {UUID_TO_BINDING[o["bindingId"]]: o["reason"] for o in res_api["omitted"]}
        if case["id"] == "C05":
            self.assertEqual(res_api["selected"], [])
            self.assertEqual(omitted_by_key, {"b03": "condition_false", "b02": "condition_false", "b01": "condition_false"})
        elif case["id"] == "C06":
            self.assertEqual(res_api["selected"], [])
            self.assertEqual(omitted_by_key, {"b03": "uncertain"})
        elif case["id"] == "C08":
            self.assertEqual(len(res_api["selected"]), 2)
            self.assertEqual(omitted_by_key, {"b01": "duplicate", "b02": "shadowed"})
        elif case["id"] == "C19":
            self.assertEqual(res_api["selected"], [])
            self.assertEqual(omitted_by_key, {"b14": "conflict", "b15": "conflict"})

    def test_all_22_reference_cases_via_vault_api_and_cli(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            skill_bodies = _seed_cases_bindings(root, fx, self.cases_data)

            for case in self.cases_data["cases"]:
                with self.subTest(case=case["id"]):
                    self._check_case(root, fx, case, skill_bodies)

    def test_remaining_target_kinds_inheritance_colliding_vaults_and_invalid_scope(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, ids, targets = fx["root"], fx["ids"], fx["targets"]

            vault_sk = _seed_skill(root, title="Vault Rule", body="Vault body.")
            it_sk = _seed_skill(root, title="IT Rule", body="IT body.")
            _seed_binding(root, skill_id=vault_sk, target=targets["V"], coverage="subtree", order=900)
            _seed_binding(root, skill_id=it_sk, target=targets["IT"], coverage="subtree", order=800)

            proj_nodir = str(storage.read_record(storage.create(root, "project", "NoDir Project", "Body.", request_id="cs3-nodir-p"))["id"])
            note_nodir = str(storage.read_record(storage.create(root, "note", "NoDir Note", "Body.", request_id="cs3-nodir-n"))["id"])
            oneoff_res = reports_api.save_issue(
                root, title="One-off Issue", body="## Статус\n\nГотово.\n\n## Риски\n\nНет.",
                template_id=ids["report_template_custom"], template_version=2, request_id="cs3-real-oneoff",
            )
            oneoff_target = {"kind": "report_issue", "id": str(oneoff_res["id"])}

            plan_sk = _seed_skill(root, title="Plan Rule", body="Plan body.")
            closed_plan_sk = _seed_skill(root, title="Closed Plan Rule", body="Closed plan body.")
            obj_sk = _seed_skill(root, title="Objective Rule", body="Objective body.")
            series_sk = _seed_skill(root, title="Series Rule", body="Series body.")
            team_parent_sk = _seed_skill(root, title="Parent Team Rule", body="Parent team body.")
            team_a_sk = _seed_skill(root, title="Team A Rule", body="Team A body.")
            person_a_sk = _seed_skill(root, title="Person A Rule", body="Person A body.")
            tmpl_v1_sk = _seed_skill(root, title="Tmpl V1 Rule", body="Tmpl v1 body.")
            tmpl_v2_sk = _seed_skill(root, title="Tmpl V2 Rule", body="Tmpl v2 body.")
            blue_sk = _seed_skill(root, title="Blue Metrics", body="Blue metrics body.")
            green_sk = _seed_skill(root, title="Green Metrics", body="Green metrics body.")

            _seed_binding(root, skill_id=plan_sk, target=targets["plan_a"], coverage="subtree", order=10)
            _seed_binding(root, skill_id=closed_plan_sk, target=targets["closed_plan"], coverage="subtree", order=10)
            _seed_binding(root, skill_id=obj_sk, target=targets["objective_a"], coverage="subtree", order=10)
            _seed_binding(root, skill_id=series_sk, target=targets["report_series_a"], coverage="subtree", order=10)
            _seed_binding(root, skill_id=team_parent_sk, target=targets["team_parent"], coverage="subtree", order=10)
            _seed_binding(root, skill_id=team_a_sk, target=targets["team_a"], coverage="subtree", order=10)
            _seed_binding(root, skill_id=person_a_sk, target=targets["person_a"], coverage="self", order=10)
            _seed_binding(root, skill_id=tmpl_v1_sk, target=targets["report_template_custom_v1"], coverage="self", order=10)
            _seed_binding(root, skill_id=tmpl_v2_sk, target=targets["report_template_custom_v2"], coverage="self", order=10)
            _seed_binding(root, skill_id=blue_sk, target=targets["Blue:metrics"], coverage="self", order=10)
            _seed_binding(root, skill_id=green_sk, target=targets["Green:metrics"], coverage="self", order=10)

            direct_targets = [
                ("milestone", targets["M"], [it_sk, vault_sk]),
                ("task_direct", targets["T_direct"], [it_sk, vault_sk]),
                ("proj_nodir", {"kind": "project", "id": proj_nodir}, [vault_sk]),
                ("note_nodir", {"kind": "note", "id": note_nodir}, [vault_sk]),
                ("person_a", targets["person_a"], [person_a_sk, vault_sk]),
                ("person_namesake", targets["person_namesake"], [vault_sk]),
                ("team_child", targets["team_child"], [vault_sk]),
                ("plan_a", targets["plan_a"], [plan_sk, vault_sk]),
                ("objective_a", targets["objective_a"], [obj_sk, it_sk, vault_sk]),
                ("kr_standalone", targets["kr_standalone"], [it_sk, vault_sk]),
                ("kr_linked", targets["kr_linked"], [obj_sk, it_sk, vault_sk]),
                ("gantt_group_a", {"kind": "gantt_group", "id": planning_api.group_card_id(ids["plan_a"], ids["gantt_group_a_key"])}, [plan_sk, vault_sk]),
                ("weekly_review_a", targets["weekly_review_a"], [closed_plan_sk, vault_sk]),
                ("report_issue_a", targets["report_issue_a"], [series_sk, vault_sk]),
                ("report_issue_oneoff", oneoff_target, [vault_sk]),
                ("report_series_a", targets["report_series_a"], [series_sk, vault_sk]),
                ("tmpl_v1", targets["report_template_custom_v1"], [tmpl_v1_sk, vault_sk]),
                ("tmpl_v2", targets["report_template_custom_v2"], [tmpl_v2_sk, vault_sk]),
                ("tmpl_builtin_v1", targets["report_template_builtin_v1"], [vault_sk]),
                ("blue_metrics", targets["Blue:metrics"], [blue_sk, it_sk, vault_sk]),
                ("green_metrics", targets["Green:metrics"], [green_sk, it_sk, vault_sk]),
            ]
            for label, tgt, expected_skills in direct_targets:
                with self.subTest(target=label):
                    q = {"target": tgt, "operation": "analyze", "audience": "owner", "purpose": "owner"}
                    cand = _call_vault(vault_api.context_candidates, root, q, now=FIXED_NOW)
                    self.assertEqual(cand["status"], "ok")
                    res = _call_vault(vault_api.context_resolve, root, {**q, "revision": cand["revision"], "votes": {}}, now=FIXED_NOW)
                    self.assertEqual(res["status"], "ok")
                    self.assertEqual([s["skillId"] for s in res["selected"]], expected_skills)

            # Invalid scope does NOT widen to vault or IT
            bad_task = planning_api.Planning(root).create_task("Mismatch", direction=ids["IT"], request_id="cs3-mismatch")
            bad_task_path = next(
                p for p in sorted((root / "Tasks").rglob("*.md"))
                if f'id: "{bad_task["id"]}"' in p.read_text(encoding="utf-8")
            )
            raw_task = bad_task_path.read_text(encoding="utf-8").replace(
                f'direction: "{ids["IT"]}"', f'project: "{proj_nodir}"\ndirection: "{ids["IT"]}"'
            )
            bad_task_path.write_text(raw_task, encoding="utf-8")
            unsaved_group = planning_api.group_card_id(ids["plan_a"], f"project/{ids['Q']}")
            for bad_tgt in (
                {"kind": "project", "id": "missing-project-id"},
                {"kind": "gantt_group", "id": unsaved_group},
                {"kind": "source", "id": ids["Blue"], "sourceKey": "unknown"},
                {"kind": "task", "id": str(bad_task["id"])},
            ):
                with self.subTest(invalid_scope=bad_tgt):
                    q = {"target": bad_tgt, "operation": "analyze", "audience": "owner", "purpose": "owner"}
                    cand = _call_vault(vault_api.context_candidates, root, q, now=FIXED_NOW)
                    self.assertEqual(cand["status"], "invalid_scope")
                    self.assertEqual(cand["candidates"], [])

            # Colliding IDs across two vaults remain completely isolated (A04)
            va, vb = build_dual_colliding_vaults(Path(tmp) / "dual")
            sk_a = _seed_skill(va["root"], title="Alpha Only", body="Alpha body.")
            sk_b = _seed_skill(vb["root"], title="Beta Only", body="Beta body.")
            _seed_binding(va["root"], skill_id=sk_a, target=va["targets"]["project"], coverage="self")
            _seed_binding(vb["root"], skill_id=sk_b, target=vb["targets"]["project"], coverage="self")
            for vault_fx, expected_sk, forbidden_body in ((va, sk_a, "Beta body."), (vb, sk_b, "Alpha body.")):
                q = {"target": vault_fx["targets"]["project"], "operation": "analyze", "audience": "owner", "purpose": "owner"}
                c_res = _call_vault(vault_api.context_candidates, vault_fx["root"], q, now=FIXED_NOW)
                r_res = _call_vault(vault_api.context_resolve, vault_fx["root"], {**q, "revision": c_res["revision"], "votes": {}}, now=FIXED_NOW)
                self.assertEqual([s["skillId"] for s in r_res["selected"]], [expected_sk])
                self.assertNotIn(forbidden_body, json.dumps(r_res, ensure_ascii=False))

    def test_skip_skill_ids_disabled_modes_utc_boundary_future_approval_and_tamper(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            _seed_cases_bindings(root, fx, self.cases_data)

            # 1. skipSkillIds: excludes narrowed rule b03 -> opens general rule b02 without changing disk bytes
            before_files = {
                p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted((root / "Settings").rglob("*"))
                if p.is_file() and p.relative_to(root).as_posix() != "Settings/State/preferences/context_usage.json"
            }
            q_skip = {
                "target": fx["targets"]["P"], "operation": "analyze", "audience": "owner", "purpose": "owner",
                "skipSkillIds": [SKILL_UUIDS["release"]],
            }
            c_skip = _call_vault(vault_api.context_candidates, root, q_skip, now=FIXED_NOW)
            self.assertEqual([UUID_TO_BINDING[c["bindingId"]] for c in c_skip["candidates"]], ["b02", "b01"])
            r_skip = _call_vault(
                vault_api.context_resolve, root,
                {**q_skip, "revision": c_skip["revision"], "votes": {BINDING_UUIDS["b02"]: "yes", BINDING_UUIDS["b01"]: "yes"}},
                now=FIXED_NOW,
            )
            self.assertEqual([UUID_TO_SKILL[s["skillId"]] for s in r_skip["selected"]], ["risk", "dependencies"])

            # Skipping dependencies excludes both b05 (T) and b01 (IT)
            q_skip_dep = {
                "target": fx["targets"]["T"], "operation": "analyze", "audience": "owner", "purpose": "owner",
                "skipSkillIds": [SKILL_UUIDS["dependencies"]],
            }
            c_skip_dep = _call_vault(vault_api.context_candidates, root, q_skip_dep, now=FIXED_NOW)
            self.assertEqual([UUID_TO_BINDING[c["bindingId"]] for c in c_skip_dep["candidates"]], ["b03", "b02"])

            after_files = {
                p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted((root / "Settings").rglob("*"))
                if p.is_file() and p.relative_to(root).as_posix() != "Settings/State/preferences/context_usage.json"
            }
            self.assertEqual(before_files, after_files)

            # Duplicate UUIDs in skipSkillIds rejected with invalid_fields
            dup_uid = SKILL_UUIDS["release"]
            with self.assertRaisesRegex(ValueError, "invalid_fields"):
                _call_vault(vault_api.context_candidates, root, {**q_skip, "skipSkillIds": [dup_uid, dup_uid]}, now=FIXED_NOW)

            # 2. UTC boundary validUntil: t1=validUntil-2s and t2=validUntil-1s share exact revision; t3=validUntil expires
            exp_sk = _seed_skill(root, title="Expiring", body="Expiring body.")
            exp_bid = _seed_binding(
                root, skill_id=exp_sk, target=fx["targets"]["Home"], coverage="self",
                operations=["analyze"], group="exp-grp", order=5, valid_until="2026-05-10T12:00:10Z",
            )
            fallback_sk = _seed_skill(root, title="Fallback Home", body="Fallback body.")
            _seed_binding(
                root, skill_id=fallback_sk, target=fx["targets"]["Home"], coverage="self",
                operations=["analyze"], group="exp-grp", order=20,
            )
            q_home = {"target": fx["targets"]["Home"], "operation": "analyze", "audience": "owner", "purpose": "owner"}
            t1, t2, t3 = "2026-05-10T12:00:08Z", "2026-05-10T12:00:09Z", "2026-05-10T12:00:10Z"
            with patch("second_brain.personalization.context_model.datetime", _fixed_clock(t1)):
                c_t1 = _call_vault(vault_api.context_candidates, root, q_home, now=t1)
            with patch("second_brain.personalization.context_model.datetime", _fixed_clock(t2)):
                c_t2 = _call_vault(vault_api.context_candidates, root, q_home, now=t2)
            self.assertEqual(c_t1["revision"], c_t2["revision"])
            self.assertEqual(c_t2["candidates"][0]["bindingId"], exp_bid)

            with patch("second_brain.personalization.context_model.datetime", _fixed_clock(t3)):
                c_t3 = _call_vault(vault_api.context_candidates, root, q_home, now=t3)
                self.assertNotEqual(c_t3["revision"], c_t2["revision"])
                self.assertEqual([c["skillId"] for c in c_t3["candidates"]], [fallback_sk, SKILL_UUIDS["priorities"]])
                stale_r = _call_vault(vault_api.context_resolve, root, {**q_home, "revision": c_t2["revision"], "votes": {}}, now=t3)
                self.assertEqual(stale_r["status"], "stale_revision")
                self.assertEqual(stale_r["selected"], [])
                ok_r = _call_vault(vault_api.context_resolve, root, {**q_home, "revision": c_t3["revision"], "votes": {}}, now=t3)
                self.assertEqual([s["skillId"] for s in ok_r["selected"]], [fallback_sk, SKILL_UUIDS["priorities"]])

            # 3. approvedAt > now is excluded prior to approval timestamp
            t_future = "2026-05-10T12:05:00Z"
            with patch("second_brain.personalization.context_model.datetime", _fixed_clock(t_future)):
                fut_sk = _seed_skill(root, title="Future Skill", body="Future body.", now=t_future)
                _seed_binding(root, skill_id=fut_sk, target=fx["targets"]["Perf"], coverage="self", operations=["answer"], now=t_future)
            q_perf = {"target": fx["targets"]["Perf"], "operation": "answer", "audience": "owner", "purpose": "owner"}
            c_before_fut = _call_vault(vault_api.context_candidates, root, q_perf, now=FIXED_NOW)
            self.assertEqual(c_before_fut["status"], "none")
            with patch("second_brain.personalization.context_model.datetime", _fixed_clock(t_future)):
                c_at_fut = _call_vault(vault_api.context_candidates, root, q_perf, now=t_future)
                self.assertEqual([c["skillId"] for c in c_at_fut["candidates"]], [fut_sk])

            # 4. Tamper in unrelated direction (Home) does NOT block IT selection; tamper in P -> needs_review (no fallback)
            home_bind_md = root / f"Settings/Workflows/Context/Bindings/{exp_bid}.md"
            home_orig = home_bind_md.read_bytes()
            home_tampered = home_orig.replace(b"order: 5\n", b"order: 99\n")
            self.assertNotEqual(home_tampered, home_orig)
            home_bind_md.write_bytes(home_tampered)
            q_it = {"target": fx["targets"]["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}
            c_it = _call_vault(vault_api.context_candidates, root, q_it, now=FIXED_NOW)
            self.assertEqual(c_it["status"], "ok")

            p_bind_md = root / f"Settings/Workflows/Context/Bindings/{BINDING_UUIDS['b03']}.md"
            p_orig = p_bind_md.read_bytes()
            p_tampered = p_orig.replace(b"order: 100\n", b"order: 101\n")
            self.assertNotEqual(p_tampered, p_orig)
            p_bind_md.write_bytes(p_tampered)
            c_tamper = _call_vault(vault_api.context_candidates, root, q_it, now=FIXED_NOW)
            self.assertEqual(c_tamper["status"], "needs_review")
            self.assertEqual(c_tamper["candidates"], [])
            r_tamper = _call_vault(
                vault_api.context_resolve, root,
                {**q_it, "revision": c_it["revision"], "votes": {BINDING_UUIDS["b03"]: "yes", BINDING_UUIDS["b02"]: "yes", BINDING_UUIDS["b01"]: "yes"}},
                now=FIXED_NOW,
            )
            self.assertIn(r_tamper["status"], ("needs_review", "stale_revision"))
            self.assertEqual(r_tamper["selected"], [])

            # 5. withoutPersonalization / audience!=owner / enabled=false -> disabled WITHOUT reading tampered/corrupt cards
            p_bind_md.write_bytes(b"\xff\xfe\x00corrupt")
            for dis_q in (
                {**q_it, "withoutPersonalization": True},
                {**q_it, "audience": "third_party"},
                {**q_it, "audience": "unknown"},
            ):
                dis_res = _call_vault(vault_api.context_candidates, root, dis_q, now=FIXED_NOW)
                self.assertEqual(dis_res["status"], "disabled")
                self.assertEqual(dis_res.get("candidates", []), [])
                dis_resolve = _call_vault(
                    vault_api.context_resolve, root,
                    {**dis_q, "revision": c_it["revision"], "votes": {}},
                    now=FIXED_NOW,
                )
                self.assertEqual(dis_resolve["status"], "disabled")
                self.assertEqual(dis_resolve.get("selected", []), [])
            _apply(root, {"action": "configure", "enabled": False, "proposals": True})
            dis_cfg = _call_vault(vault_api.context_candidates, root, q_it, now=FIXED_NOW)
            self.assertEqual(dis_cfg["status"], "disabled")
            self.assertEqual(dis_cfg.get("candidates", []), [])
            p_bind_md.write_bytes(p_orig)
            home_bind_md.write_bytes(home_orig)
            _apply(root, {"action": "configure", "enabled": True, "proposals": True})

            # 6. Pausing narrowed rule b03 opens general rule b02 (same group) without altering b02
            _apply(root, {"action": "pause", "id": BINDING_UUIDS["b03"]})
            c_paused = _call_vault(vault_api.context_candidates, root, q_it, now=FIXED_NOW)
            self.assertEqual([UUID_TO_BINDING[c["bindingId"]] for c in c_paused["candidates"]], ["b02", "b01"])
            r_paused = _call_vault(
                vault_api.context_resolve, root,
                {**q_it, "revision": c_paused["revision"], "votes": {BINDING_UUIDS["b02"]: "yes", BINDING_UUIDS["b01"]: "yes"}},
                now=FIXED_NOW,
            )
            self.assertEqual([UUID_TO_SKILL[s["skillId"]] for s in r_paused["selected"]], ["risk", "dependencies"])

    def test_manual_obsidian_binding_edits_never_bypass_needs_review_cs02(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root, targets = fx["root"], fx["targets"]
            broad_sk = _seed_skill(root, title="Broad IT", body="Broad IT body.")
            spec_sk = _seed_skill(root, title="Spec P", body="Spec P body.")
            home_sk = _seed_skill(root, title="Home Unrelated", body="Home body.")
            broad_bid = _seed_binding(
                root, skill_id=broad_sk, target=targets["IT"], coverage="subtree",
                operations=["analyze", "prepare"], purpose="owner", group="grp-cs02", order=500,
            )
            home_bid = _seed_binding(
                root, skill_id=home_sk, target=targets["Home"], coverage="self",
                operations=["analyze"], purpose="owner", order=10,
            )
            home_md = root / f"Settings/Workflows/Context/Bindings/{home_bid}.md"
            home_md.write_bytes(home_md.read_bytes().replace(b'coverage: "self"\n', b'coverage: "subtree"\n'))

            later = "2026-05-12T00:00:00Z"
            cases: list[tuple[str, dict[str, Any], bytes, bytes, dict[str, Any], str]] = [
                ("extend_expired_valid_until", {"target": targets["P"], "operations": ["analyze"], "valid_until": "2026-05-11T00:00:00Z"},
                 b'validUntil: "2026-05-11T00:00:00Z"', b'validUntil: "2026-06-01T00:00:00Z"',
                 {"target": targets["P"], "operation": "analyze", "purpose": "owner"}, later),
                ("expand_operations", {"target": targets["P"], "operations": ["prepare"]},
                 b'operations: ["prepare"]', b'operations: ["analyze", "prepare"]',
                 {"target": targets["P"], "operation": "analyze", "purpose": "owner"}, FIXED_NOW),
                ("coverage_self_to_subtree", {"target": targets["P"], "coverage": "self", "operations": ["prepare"]},
                 b'coverage: "self"', b'coverage: "subtree"',
                 {"target": targets["T"], "operation": "prepare", "purpose": "owner"}, FIXED_NOW),
                ("move_target_into_chain", {"target": targets["Q"], "coverage": "self", "operations": ["analyze"]},
                 fx["ids"]["Q"].encode(), fx["ids"]["P"].encode(),
                 {"target": targets["P"], "operation": "analyze", "purpose": "owner"}, FIXED_NOW),
                ("move_target_out_of_chain", {"target": targets["P"], "coverage": "self", "operations": ["analyze"]},
                 fx["ids"]["P"].encode(), fx["ids"]["Q"].encode(),
                 {"target": targets["P"], "operation": "analyze", "purpose": "owner"}, FIXED_NOW),
                ("malformed_purpose_list", {"target": targets["P"], "operations": ["analyze"], "purpose": "deliverable"},
                 b'purpose: "deliverable"', b'purpose: ["owner"]',
                 {"target": targets["P"], "operation": "analyze", "purpose": "owner"}, FIXED_NOW),
                ("empty_operations", {"target": targets["P"], "operations": ["prepare"]},
                 b'operations: ["prepare"]', b"operations: []",
                 {"target": targets["P"], "operation": "analyze", "purpose": "owner"}, FIXED_NOW),
                ("malformed_valid_until", {"target": targets["P"], "operations": ["analyze"], "valid_until": "2026-05-11T00:00:00Z"},
                 b'validUntil: "2026-05-11T00:00:00Z"', b'validUntil: "not-a-date"',
                 {"target": targets["P"], "operation": "analyze", "purpose": "owner"}, later),
            ]
            for label, seed_kw, needle, repl, query_base, moment in cases:
                with self.subTest(case=label):
                    bid = _seed_binding(root, skill_id=spec_sk, group="grp-cs02", order=100, **seed_kw)
                    bind_md = root / f"Settings/Workflows/Context/Bindings/{bid}.md"
                    raw = bind_md.read_bytes()
                    alt = raw.replace(needle, repl)
                    self.assertNotEqual(alt, raw, f"Failed to tamper {label}: {raw!r}")
                    q = {**query_base, "audience": "owner"}
                    with patch("second_brain.personalization.context_model.datetime", _fixed_clock(moment)):
                        c_pre = _call_vault(vault_api.context_candidates, root, q, now=moment)
                    bind_md.write_bytes(alt)
                    try:
                        with patch("second_brain.personalization.context_model.datetime", _fixed_clock(moment)):
                            cand_nr = _call_vault(vault_api.context_candidates, root, q, now=moment)
                            self.assertEqual((cand_nr["status"], cand_nr["candidates"]), ("needs_review", []))
                            res_nr = _call_vault(vault_api.context_resolve, root, {**q, "revision": c_pre["revision"], "votes": {}}, now=moment)
                            self.assertIn(res_nr["status"], ("needs_review", "stale_revision"))
                            self.assertEqual(res_nr["selected"], [])
                    finally:
                        _apply(root, {"action": "forget", "id": bid})

            # Unrelated direction tamper on Home stays isolated -> BroadIT still matches cleanly on P
            q_p = {"target": targets["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}
            cand_ok = _call_vault(vault_api.context_candidates, root, q_p, now=FIXED_NOW)
            self.assertEqual(cand_ok["status"], "ok")
            self.assertEqual([c["bindingId"] for c in cand_ok["candidates"]], [broad_bid])

    def test_resolve_33_bindings_over_budget_narrow_scope_cs40(self) -> None:
        with TemporaryDirectory() as tmp, patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(Path(tmp) / "vault")
            root = fx["root"]
            q_p = {"target": fx["targets"]["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}
            for i in range(33):
                sk = _seed_skill(root, title=f"Навык {i}", body=f"Тело {i}.")
                _seed_binding(root, skill_id=sk, target=fx["targets"]["P"], coverage="self", match="when", condition=f"Когда {i}", order=i)
            cand = _call_vault(vault_api.context_candidates, root, q_p, now=FIXED_NOW)
            self.assertEqual((cand["status"], cand["count"], cand["limit"], cand["hint"]), ("over_budget", 33, 32, "narrow_scope"))
            # Direct resolve/verify with 33 applicable bindings fails early with narrow_scope even without votes
            res = _call_vault(vault_api.context_resolve, root, {**q_p, "revision": cand["revision"], "votes": {}}, now=FIXED_NOW)
            self.assertEqual((res["status"], res["count"], res["limit"], res["byteLimit"], res["hint"]), ("over_budget", 33, 32, 4096, "narrow_scope"))
            self.assertGreater(res["bytes"], 4096)
            self.assertEqual((res["selected"], res["omitted"]), ([], []))
            ver = _call_vault(vault_api.context_verify, root, {**q_p, "revision": cand["revision"], "votes": {}}, now=FIXED_NOW)
            self.assertEqual((ver["status"], ver["count"], ver["limit"], ver["hint"]), ("over_budget", 33, 32, "narrow_scope"))


if __name__ == "__main__":
    unittest.main()
