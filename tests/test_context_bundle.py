"""Black-box acceptance & regression tests for CLI context-bundle/handoff and MCP context_bundle."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, Mapping
import unittest
from unittest.mock import patch

from examples import planning_vault
from second_brain import mcp_server
from second_brain.core import storage
from second_brain.inbox.api import Batch, Inbox
from second_brain.people.api import Teams
from second_brain.planning.api import Gantt, Planning
from second_brain.project_records.api import read_updates, write_update
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli
    from .context_skills_fixture import FIXED_NOW, build_context_skills_vault
    from .mcp_server_fixture import MCPServerFixture
else:
    from cli_test_helpers import run_cli
    from context_skills_fixture import FIXED_NOW, build_context_skills_vault
    from mcp_server_fixture import MCPServerFixture


def _fixed_clock(moment_utc: str) -> type[datetime]:
    moment = datetime.strptime(moment_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> _Clock:
            dt = moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)
            return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)

    return _Clock


def _owner_apply(root: Path, payload: Mapping[str, Any], *, now: str = FIXED_NOW) -> dict[str, Any]:
    rev = vault_api.context_owner_view(root, now=now)["revision"]
    return vault_api.context_owner_apply(root, payload, rev, now=now)


def _seed_skill(root: Path, title: str, body: str, *, now: str = FIXED_NOW) -> str:
    res = _owner_apply(root, {"action": "save_skill", "skill": {"title": title, "body": body}}, now=now)
    return str(res["affected"][0]["id"])


def _seed_binding(
    root: Path,
    *,
    skill_id: str,
    target: Mapping[str, Any],
    coverage: str = "self",
    operations: list[str] | None = None,
    match: str = "always",
    condition: str | None = None,
    group: str | None = None,
    order: int = 100,
    now: str = FIXED_NOW,
) -> str:
    binding: dict[str, Any] = {
        "skillId": skill_id,
        "target": dict(target),
        "coverage": coverage,
        "operations": operations or ["analyze"],
        "purpose": "owner",
        "match": match,
        "order": order,
    }
    if condition is not None:
        binding["condition"] = condition
    if group is not None:
        binding["group"] = group
    res = _owner_apply(root, {"action": "save_binding", "binding": binding}, now=now)
    return str(res["affected"][0]["id"])


def _compact_bytes(payload: Mapping[str, Any]) -> int:
    return len(json.dumps(payload, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


class ContextBundleCLITests(unittest.TestCase):
    def test_cli_context_bundle_and_handoff_alias_plus_strict_stdin_validation(self) -> None:
        with TemporaryDirectory() as tmp:
            vault = planning_vault.generate(Path(tmp) / "ThreeDirs")
            records = {rec["title"]: rec for _, rec in storage.iter_records(vault)}
            proj = records["Переезд базы заказов"]
            target = {"kind": "project", "id": proj["id"]}
            req = json.dumps({"target": target, "operation": "analyze"}, ensure_ascii=False)

            res_bundle = run_cli(vault, "context-bundle", "--stdin", stdin=req, json_flag=True)
            self.assertEqual(res_bundle.returncode, 0, res_bundle.stderr)
            res_handoff = run_cli(vault, "handoff", "--stdin", stdin=req, json_flag=True)
            self.assertEqual(res_handoff.returncode, 0, res_handoff.stderr)
            self.assertEqual(res_bundle.stdout, res_handoff.stdout)

            data = json.loads(res_bundle.stdout)
            self.assertEqual(data["handoffVersion"], "1")
            self.assertIs(data["privacyFiltered"], True)
            self.assertEqual(data["target"], target)
            self.assertEqual(data["taskRef"]["id"], proj["id"])
            self.assertEqual(data["maxBytes"], 8500)
            self.assertIs(data["budgetTruncated"], False)
            self.assertRegex(data["revision"], r"^[0-9a-f]{64}$")
            self.assertTrue(data["verifiedContext"])

            # Strict stdin validation: duplicate keys, NaN/Infinity, non-UTF-8, non-object, oversized > 65536 B.
            bad_inputs: list[str | bytes] = [
                '{"target":{"kind":"vault"},"target":{"kind":"vault"},"operation":"analyze"}',
                '{"target":{"kind":"vault"},"operation":"analyze","maxBytes":NaN}',
                '{"target":{"kind":"vault"},"operation":"analyze","maxBytes":Infinity}',
                b'\xff\xfe{"target":{"kind":"vault"},"operation":"analyze"}',
                json.dumps([{"target": {"kind": "vault"}, "operation": "analyze"}]),
                ('{"target":{"kind":"vault"},"operation":"analyze","pad":"' + ("x" * 66000) + '"}'),
            ]
            for idx, bad in enumerate(bad_inputs):
                with self.subTest(case=idx):
                    for cmd in ("context-bundle", "handoff"):
                        out = run_cli(vault, cmd, "--stdin", stdin=bad, json_flag=True)
                        self.assertNotEqual(out.returncode, 0, f"{cmd} accepted invalid stdin case {idx}")

            # Reject missing --stdin.
            missing_flag = run_cli(vault, "context-bundle", json_flag=True)
            self.assertNotEqual(missing_flag.returncode, 0)


class ContextBundleMCPAndSelectionTests(MCPServerFixture):
    def setUp(self) -> None:
        super().setUp()
        self.fx = build_context_skills_vault(self.root / "ThreeDirVault")
        self.vroot: Path = self.fx["root"]
        self.targets: dict[str, dict[str, Any]] = self.fx["targets"]
        self.server = mcp_server.SecondBrainMCPServer(self.vroot, lang="en")
        self.addCleanup(self.server.close)
        self.call = self._call_helper(self.server)

    def test_mcp_schema_annotations_and_restricted_gateway_block(self) -> None:
        tools = {t["name"]: t for t in mcp_server.tool_definitions()}
        self.assertIn("context_bundle", tools)
        schema = tools["context_bundle"]
        self.assertIs(schema["inputSchema"]["additionalProperties"], False)
        self.assertEqual(schema["inputSchema"]["required"], ["target", "operation"])
        self.assertEqual(
            schema["annotations"],
            {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        )

        # JSON-RPC tools/call works normally.
        rpc_res = self.server.handle_message(json.dumps({
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "context_bundle", "arguments": {"target": self.targets["P"], "operation": "analyze"}},
        }))
        assert rpc_res is not None
        self.assertFalse(rpc_res["result"]["isError"], rpc_res)
        self.assertIs(rpc_res["result"]["structuredContent"]["privacyFiltered"], True)

        # Restricted binding hides context_bundle from tools/list and rejects tools/call.
        self.server.binding = SimpleNamespace(restricted=True, current=lambda: True)  # type: ignore[assignment]
        listed = self.server.handle_message(json.dumps({"jsonrpc": "2.0", "id": 11, "method": "tools/list"}))
        assert listed is not None
        names = [t["name"] for t in listed["result"]["tools"]]
        self.assertNotIn("context_bundle", names)
        self.assertEqual(names, ["record_get"])

        blocked = self.server.handle_message(json.dumps({
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {"name": "context_bundle", "arguments": {"target": self.targets["P"], "operation": "analyze"}},
        }))
        assert blocked is not None
        self.assertEqual(blocked["error"]["code"], -32601)
        self.assertEqual(self.call("context_bundle", {"target": self.targets["P"], "operation": "analyze"}, expect_error=True), "Method not found")

    def test_when_and_always_selection_across_pages_plus_votes_and_stale_revision(self) -> None:
        with patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            # 1) >8 always bindings across 2 pages (2 distinct winners + 8 shadowed/duplicate -> auto-resolves selected).
            s_one = _seed_skill(self.vroot, "Always One", "ALWAYS_BODY_ONE")
            s_two = _seed_skill(self.vroot, "Always Two", "ALWAYS_BODY_TWO")
            _seed_binding(self.vroot, skill_id=s_one, target=self.targets["P"], group="g1", order=10)
            _seed_binding(self.vroot, skill_id=s_two, target=self.targets["P"], group="g2", order=20)
            for idx in range(8):
                _seed_binding(
                    self.vroot,
                    skill_id=s_one,
                    target=self.targets["IT"],
                    coverage="subtree",
                    group="g1",
                    order=30 + idx,
                )

            auto_res = self.call("context_bundle", {"target": self.targets["P"], "operation": "analyze"})
            self.assertEqual(auto_res["skillsStatus"], "ok")
            self.assertEqual(len(auto_res["candidates"]), 10)
            self.assertEqual({item["skillId"] for item in auto_res["selected"]}, {s_one, s_two})
            self.assertEqual({item["body"] for item in auto_res["selected"]}, {"ALWAYS_BODY_ONE", "ALWAYS_BODY_TWO"})
            self.assertEqual(len(auto_res["omitted"]), 8)

            # 2) Add a 'when' binding on page 2 (candidate #11, depth=1, order=900 so it sorts after depth=0 and order=30..37).
            # Without votes: NEVER evaluates 'when' or returns 'when' body, and selected MUST be [].
            s_when = _seed_skill(self.vroot, "When Page2", "WHEN_PAGE2_BODY_SECRET")
            b_when = _seed_binding(
                self.vroot,
                skill_id=s_when,
                target=self.targets["IT"],
                coverage="subtree",
                match="when",
                condition="When analyzing release dependencies",
                group="g3",
                order=900,
            )

            no_votes = self.call("context_bundle", {"target": self.targets["P"], "operation": "analyze"})
            self.assertEqual(no_votes["skillsStatus"], "ok")
            self.assertEqual(len(no_votes["candidates"]), 11)
            self.assertEqual(no_votes["candidates"][-1]["bindingId"], b_when)
            self.assertEqual(no_votes["candidates"][-1]["match"], "when")
            self.assertEqual(no_votes["selected"], [])
            self.assertNotIn("WHEN_PAGE2_BODY_SECRET", json.dumps(no_votes, ensure_ascii=False))
            sel_rev = no_votes["selectionRevision"]
            self.assertRegex(sel_rev, r"^[0-9a-f]{64}$")

            # 3) With votes + selection_revision: resolves in same transaction (yes -> selected, no -> omitted).
            voted_yes = self.call("context_bundle", {
                "target": self.targets["P"],
                "operation": "analyze",
                "votes": {b_when: "yes"},
                "selection_revision": sel_rev,
            })
            self.assertEqual(voted_yes["skillsStatus"], "ok")
            self.assertEqual({item["skillId"] for item in voted_yes["selected"]}, {s_one, s_two, s_when})
            self.assertIn("WHEN_PAGE2_BODY_SECRET", {item["body"] for item in voted_yes["selected"]})

            voted_no = self.call("context_bundle", {
                "target": self.targets["P"],
                "operation": "analyze",
                "votes": {b_when: "no"},
                "selection_revision": sel_rev,
            })
            self.assertEqual(voted_no["skillsStatus"], "ok")
            self.assertNotIn(s_when, {item["skillId"] for item in voted_no["selected"]})
            self.assertIn({"bindingId": b_when, "reason": "condition_false"}, voted_no["omitted"])

            # Pairing validation: votes without selection_revision or selection_revision without votes fails.
            self.call("context_bundle", {"target": self.targets["P"], "operation": "analyze", "votes": {b_when: "yes"}}, expect_error=True)
            self.call("context_bundle", {"target": self.targets["P"], "operation": "analyze", "selection_revision": sel_rev}, expect_error=True)

            # 4) stale_revision returns updated selectionRevision.
            s_extra = _seed_skill(self.vroot, "Extra Skill", "EXTRA_BODY")
            _seed_binding(self.vroot, skill_id=s_extra, target=self.targets["P"], match="when", condition="Extra", group="g4", order=950)
            stale = self.call("context_bundle", {
                "target": self.targets["P"],
                "operation": "analyze",
                "votes": {b_when: "yes"},
                "selection_revision": sel_rev,
            })
            self.assertEqual(stale["skillsStatus"], "stale_revision")
            self.assertRegex(stale["selectionRevision"], r"^[0-9a-f]{64}$")
            self.assertNotEqual(stale["selectionRevision"], sel_rev)

    def test_byte_budget_validation_glossary_and_deterministic_tail_trimming(self) -> None:
        # Glossary entry in IT direction.
        g_rev = vault_api.glossary_owner_view(self.vroot)["revision"]
        vault_api.glossary_owner_apply(
            self.vroot,
            {"action": "save", "term": "CanaryGate", "aliases": ["CG"], "definition": "Release gate check.", "scope": "direction", "scopeId": self.fx["ids"]["IT"]},
            g_rev,
        )

        # Long note in Perfumery direction to trigger verifiedContext tail trimming under a tight budget.
        long_lines = [f"Line {idx:03d}: cedar and bergamot sample evaluation note." for idx in range(1, 140)]
        long_note_path = storage.create(self.vroot, "note", "Long Perfume Log", "\n".join(long_lines), direction=self.fx["ids"]["Perf"])
        long_note_id = str(storage.read_record(long_note_path)["id"])

        # Reject bools, out-of-range, and mismatched max_bytes != max_chars.
        for bad_args in (
            {"target": self.targets["P"], "operation": "analyze", "max_bytes": True},
            {"target": self.targets["P"], "operation": "analyze", "max_chars": False},
            {"target": self.targets["P"], "operation": "analyze", "max_bytes": 1999},
            {"target": self.targets["P"], "operation": "analyze", "max_bytes": 40001},
            {"target": self.targets["P"], "operation": "analyze", "max_bytes": 2500, "max_chars": 3000},
        ):
            with self.subTest(bad_args=bad_args):
                self.call("context_bundle", bad_args, expect_error=True)

        # Mismatched camelCase vs snake_case via vault_api.build_context_bundle.
        with self.assertRaisesRegex(ValueError, "invalid_fields"):
            vault_api.build_context_bundle(
                self.vroot,
                {"target": self.targets["P"], "operation": "analyze", "maxBytes": 2500, "maxChars": 3000},
            )

        # Tight budget deterministically tail-trims verifiedContext and stays <= max_bytes.
        res1 = self.call("context_bundle", {
            "target": {"kind": "note", "id": long_note_id},
            "operation": "analyze",
            "max_bytes": 2000,
        })
        res2 = self.call("context_bundle", {
            "target": {"kind": "note", "id": long_note_id},
            "operation": "analyze",
            "max_chars": 2000,
        })
        self.assertEqual(res1, res2)
        self.assertIs(res1["budgetTruncated"], True)
        self.assertEqual(res1["maxBytes"], 2000)
        self.assertLessEqual(_compact_bytes(res1), 2000)
        self.assertEqual(res1["taskRef"]["id"], long_note_id)
        self.assertTrue(res1["verifiedContext"])
        self.assertIn("Line 001:", res1["verifiedContext"][0]["text"])
        self.assertNotIn("Line 139:", res1["verifiedContext"][0]["text"])

        # include_glossary=True attaches active glossary entries for the chain.
        with_gl = self.call("context_bundle", {
            "target": self.targets["P"],
            "operation": "analyze",
            "include_glossary": True,
        })
        self.assertTrue(with_gl.get("glossary"))
        self.assertEqual(with_gl["glossary"][0]["term"], "CanaryGate")
        self.assertIs(with_gl["glossary"][0]["dataOnly"], True)

    def test_privacy_barriers_across_targets_and_zero_leakage(self) -> None:
        # 1) Create an original source, cite it in direction/project/task, then restrict it via Batch personal=True.
        secret_source_canary = "RESTRICTED_SOURCE_SECRET_9911"
        raw_quote = f"2026-05-09. {secret_source_canary} confirmed."
        raw_bytes = raw_quote.encode("utf-8")
        digest = sha256(raw_bytes).hexdigest()
        orig_rel = f"Sources/Originals/{digest}.txt"
        (self.vroot / orig_rel).write_bytes(raw_bytes)
        src_ref = {"path": orig_rel, "line": 1, "quote": raw_quote}

        # Reference source in direction, project, and task while shared.
        dir_id = self.fx["ids"]["IT"]
        dir_up = read_updates(self.vroot, dir_id)
        write_update(self.vroot, dir_id, field="brief", text=raw_quote, sources=[src_ref], revision=dir_up["revision"])

        proj_id = self.fx["ids"]["P"]
        proj_up = read_updates(self.vroot, proj_id)
        write_update(self.vroot, proj_id, field="brief", text=raw_quote, sources=[src_ref], revision=proj_up["revision"])

        task_id = self.fx["ids"]["T"]
        task_card = Planning(self.vroot).task(task_id)
        Gantt(self.vroot).edit({
            "id": task_id,
            "field": "latest",
            "actor": "ai",
            "date": "2026-05-09",
            "revision": task_card["revision"],
            "sources": [src_ref],
            "text": raw_quote,
        })

        # Now restrict the original source via Inbox Batch personal=True.
        inbox_rel = "Inbox/PrivateSession.txt"
        (self.vroot / inbox_rel).write_bytes(raw_bytes)
        Batch(self.vroot).apply({
            "path": inbox_rel,
            "revision": digest,
            "actions": [{"kind": "context", "line": 1, "quote": raw_quote, "personal": True}],
        })

        # 2) Create a person with a personal observation (## Личные наблюдения) via Inbox.process, and a team.
        personal_obs_canary = "PERSONAL_OBSERVATION_CANARY_7744"
        meeting_rel = "Inbox/MeetingCanary.md"
        meeting_text = (
            "# Meeting 2026-05-09\n\n"
            "Shared role: Lead architect.\n"
            f"Personal note: {personal_obs_canary}.\n"
        )
        (self.vroot / meeting_rel).write_text(meeting_text, encoding="utf-8")
        inbox_svc = Inbox(self.vroot)
        prev = inbox_svc.preview(meeting_rel)
        proc = inbox_svc.process({
            "path": meeting_rel,
            "revision": prev["revision"],
            "person": {"new": True, "name": "Мария Волкова"},
            "facts": [
                {"kind": "role", "direction": dir_id, "visibility": "shared", "line": 3, "text": "Shared role: Lead architect."},
                {"kind": "observation", "direction": dir_id, "visibility": "personal", "line": 4, "text": f"Personal note: {personal_obs_canary}."},
            ],
        })
        person_id = str(proc["person"]["id"])
        teams = Teams(self.vroot)
        team_rec = teams.create("Privacy Team", request_id="cb-priv-team")
        teams.member(team_rec["id"], person_id, present=True, revision=team_rec["revision"])

        # 3) Check project, direction, task, note, person, and team targets.
        forbidden_tokens = (
            secret_source_canary,
            personal_obs_canary,
            "Личные наблюдения",
            "People/",
            "Settings/Owner.md",
            "Inbox/",
            "Sources/Originals/",
        )
        check_targets: list[dict[str, Any]] = [
            self.targets["P"],
            self.targets["IT"],
            self.targets["T"],
            self.targets["Sample"],
            {"kind": "person", "id": person_id},
            {"kind": "team", "id": team_rec["id"]},
        ]
        for target in check_targets:
            with self.subTest(target=target):
                bundle = self.call("context_bundle", {"target": target, "operation": "analyze", "max_bytes": 20000})
                self.assertIs(bundle["privacyFiltered"], True)
                serialized = json.dumps(bundle, ensure_ascii=False)
                for token in forbidden_tokens:
                    self.assertNotIn(token, serialized)
                for item in bundle["verifiedContext"]:
                    self.assertFalse(item["path"].startswith(("People/", "Settings/", "Inbox/", "Sources/Originals/")))
                if target["kind"] in ("person", "team"):
                    self.assertEqual(bundle["verifiedContext"], [])
                    self.assertEqual(set(bundle["taskRef"].keys()), {"kind", "id", "title", "revision"})


if __name__ == "__main__":
    unittest.main()
