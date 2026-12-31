"""Black-box acceptance & regression tests for MCP record_get compact/slice, personalization context actions, and SERVER_INSTRUCTIONS."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping
import unittest
from unittest.mock import patch
import uuid

from second_brain import mcp_server
from second_brain.core import storage
from second_brain.inbox.api import Batch
from second_brain.interfaces.mcp.mcp_schemas.mcp_tools_common import SERVER_INSTRUCTIONS
from second_brain.interfaces.record_access import full_record
from second_brain.project_records.api import read_updates, write_update
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli_json
    from .context_skills_fixture import FIXED_NOW, build_context_skills_vault
    from .mcp_server_fixture import MCPServerFixture
else:
    from cli_test_helpers import run_cli_json
    from context_skills_fixture import FIXED_NOW, build_context_skills_vault
    from mcp_server_fixture import MCPServerFixture

READ = "personalization_read"
WRITE = "personalization_manage"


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
    match: str = "always",
    condition: str | None = None,
    group: str | None = None,
    order: int = 100,
    now: str = FIXED_NOW,
) -> str:
    binding: dict[str, Any] = {
        "skillId": skill_id,
        "target": dict(target),
        "coverage": "self",
        "operations": ["analyze"],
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


def _compact_json_bytes(payload: Mapping[str, Any]) -> int:
    return len(json.dumps(payload, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


class MCPRecordCompactAndContextTests(MCPServerFixture):
    def setUp(self) -> None:
        super().setUp()
        self.fx = build_context_skills_vault(self.root / "ThreeDirVault")
        self.vroot: Path = self.fx["root"]
        self.targets: dict[str, dict[str, Any]] = self.fx["targets"]
        self.server = mcp_server.SecondBrainMCPServer(self.vroot, lang="en")
        self.addCleanup(self.server.close)
        self.call = self._call_helper(self.server)

    def test_record_get_backward_compat_compact_paging_section_and_redaction(self) -> None:
        long_sec1 = "\n".join(f"Alpha line {i:03d}: release verification note." for i in range(1, 55))
        long_sec2 = "\n".join(f"Beta line {i:03d}: cedarwood distillation log." for i in range(1, 45))
        note_body = f"## Alpha Section\n\n{long_sec1}\n\n## Beta Section\n\n{long_sec2}\n"
        note_path = storage.create(
            self.vroot,
            "note",
            "Long Multi-Section Note",
            note_body,
            direction=self.fx["ids"]["IT"],
            aliases=["LMSN"],
        )
        note_id = str(storage.read_record(note_path)["id"])

        # 1) Backward compatibility: default record_get(id=...) matches full_record exactly.
        legacy = self.call("record_get", {"id": note_id})
        expected_legacy = full_record(self.vroot, note_id)
        self.assertEqual(legacy, expected_legacy)
        self.assertIn("Alpha line 054:", legacy["body"])
        self.assertIn("Beta line 044:", legacy["body"])

        # 2) Opt-in compact=True with max_chars=1200: 1-based file-line sections, bounded body, cursor, and paging.
        first_page = self.call("record_get", {"id": note_id, "compact": True, "max_chars": 1200})
        self.assertEqual(first_page["id"], note_id)
        self.assertEqual(first_page["revision"], expected_legacy["revision"])
        self.assertEqual(first_page["path"], expected_legacy["path"])
        self.assertEqual(first_page["body_start"], expected_legacy["body_start"])
        self.assertNotIn("raw", first_page)
        self.assertNotIn("field_lines", first_page)
        self.assertNotIn("projectUpdates", first_page)
        self.assertLessEqual(_compact_json_bytes(first_page), 1200)
        self.assertIs(first_page["truncated"], True)
        self.assertEqual(first_page["lineStart"], first_page["body_start"])
        self.assertIsInstance(first_page["nextStart"], int)
        self.assertEqual(first_page["nextStart"], first_page["lineEnd"] + 1)

        sections = first_page["sections"]
        self.assertEqual([s["title"] for s in sections], ["Alpha Section", "Beta Section"])
        self.assertEqual(sections[0]["start"], first_page["body_start"])
        self.assertEqual(sections[1]["level"], 2)
        self.assertGreater(sections[1]["start"], sections[0]["end"])

        # Verify 1-based file line coordinates match the underlying file lines.
        file_lines = note_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(file_lines[sections[0]["start"] - 1], "## Alpha Section")
        self.assertEqual(file_lines[sections[1]["start"] - 1], "## Beta Section")

        # Page forward using line_start=nextStart until truncated=False.
        collected_lines = first_page["body"].splitlines()
        cursor = first_page["nextStart"]
        pages = 1
        while cursor is not None:
            nxt = self.call("record_get", {"id": note_id, "compact": True, "max_chars": 1200, "line_start": cursor})
            self.assertLessEqual(_compact_json_bytes(nxt), 1200)
            self.assertEqual(nxt["lineStart"], cursor)
            collected_lines.extend(nxt["body"].splitlines())
            cursor = nxt["nextStart"]
            pages += 1
            self.assertLess(pages, 20)
        self.assertEqual(collected_lines, file_lines[first_page["body_start"] - 1 :])

        # 3) Reading by section=... returns exact section lines and cursor boundaries.
        beta = self.call("record_get", {"id": note_id, "section": "beta section", "max_chars": 10000})
        self.assertIs(beta["truncated"], False)
        self.assertIsNone(beta["nextStart"])
        self.assertEqual(beta["lineStart"], sections[1]["start"])
        self.assertEqual(beta["lineEnd"], sections[1]["end"])
        self.assertIn("Beta line 044:", beta["body"])
        self.assertNotIn("Alpha line 001:", beta["body"])

        # 4) projects.redact_card masking is preserved in compact & section reads.
        secret_canary = "COMPACT_SECRET_SOURCE_4412"
        raw_quote = f"2026-05-09. {secret_canary} private release detail."
        raw_bytes = raw_quote.encode("utf-8")
        digest = sha256(raw_bytes).hexdigest()
        orig_rel = f"Sources/Originals/{digest}.txt"
        (self.vroot / orig_rel).write_bytes(raw_bytes)
        proj_id = self.fx["ids"]["P"]
        proj_up = read_updates(self.vroot, proj_id)
        write_update(
            self.vroot,
            proj_id,
            field="brief",
            text=raw_quote,
            sources=[{"path": orig_rel, "line": 1, "quote": raw_quote}],
            revision=proj_up["revision"],
        )
        inbox_rel = "Inbox/CompactPrivacy.txt"
        (self.vroot / inbox_rel).write_bytes(raw_bytes)
        Batch(self.vroot).apply({
            "path": inbox_rel,
            "revision": digest,
            "actions": [{"kind": "context", "line": 1, "quote": raw_quote, "personal": True}],
        })
        proj_compact = self.call("record_get", {"id": proj_id, "compact": True})
        self.assertIs(proj_compact.get("restricted"), True)
        self.assertIn("[…]", proj_compact["body"])
        self.assertNotIn(secret_canary, json.dumps(proj_compact, ensure_ascii=False))

    def test_record_get_negative_validation(self) -> None:
        note_path = storage.create(
            self.vroot,
            "note",
            "Validation Note",
            "## Only Section\nLine 1\nLine 2\n",
            direction=self.fx["ids"]["IT"],
        )
        note_id = str(storage.read_record(note_path)["id"])
        env_id = self.fx["ids"]["Blue"]

        invalid_calls: list[dict[str, Any]] = [
            {"id": note_id, "brief": True, "compact": True},
            {"id": note_id, "brief": True, "max_chars": 2000},
            {"id": note_id, "brief": True, "line_start": 1},
            {"id": note_id, "brief": True, "section": "Only Section"},
            {"id": note_id, "section": "Only Section", "line_start": 1},
            {"id": note_id, "section": "Only Section", "line_end": 5},
            {"id": note_id, "line_end": 5},
            {"id": note_id, "line_start": 10, "line_end": 5},
            {"id": note_id, "section": "Does Not Exist"},
            {"id": note_id, "line_start": 9999},
            {"id": env_id, "source_key": "metrics", "compact": True},
            {"id": env_id, "source_key": "metrics", "max_chars": 2000},
            {"compact": True},
            {"max_chars": 2000},
            {"line_start": 1},
            {"section": "Only Section"},
        ]
        for bad in invalid_calls:
            with self.subTest(bad=bad):
                self.call("record_get", bad, expect_error=True)

    def test_personalization_read_and_manage_situational_context_actions(self) -> None:
        with patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            # Seed 9 skills (8 always + 1 when on page 2) so context_candidates paginates across 2 pages.
            s_win = _seed_skill(self.vroot, "Always Winner", "WINNER_BODY")
            _seed_binding(self.vroot, skill_id=s_win, target=self.targets["P"], group="g_win", order=10)
            for idx in range(7):
                _seed_binding(self.vroot, skill_id=s_win, target=self.targets["P"], group="g_win", order=20 + idx)
            s_when = _seed_skill(self.vroot, "When Skill", "WHEN_SKILL_BODY")
            b_when = _seed_binding(
                self.vroot,
                skill_id=s_when,
                target=self.targets["P"],
                match="when",
                condition="When checking release criteria",
                group="g_when",
                order=200,
            )

            # 1) context_candidates with pagination (offset + selection_revision / revision)
            page1 = self.call(READ, {"action": "context_candidates", "target": self.targets["P"], "operation": "analyze"})
            self.assertEqual(page1["status"], "ok")
            self.assertEqual(len(page1["candidates"]), 8)
            self.assertEqual(page1["nextOffset"], 8)
            sel_rev = page1["revision"]
            self.assertRegex(sel_rev, r"^[0-9a-f]{64}$")

            page2_sel = self.call(READ, {
                "action": "context_candidates",
                "target": self.targets["P"],
                "operation": "analyze",
                "offset": 8,
                "selection_revision": sel_rev,
            })
            page2_rev = self.call(READ, {
                "action": "context_candidates",
                "target": self.targets["P"],
                "operation": "analyze",
                "offset": 8,
                "revision": sel_rev,
            })
            self.assertEqual(page2_sel, page2_rev)
            self.assertEqual(len(page2_sel["candidates"]), 1)
            self.assertEqual(page2_sel["candidates"][0]["bindingId"], b_when)
            self.assertIsNone(page2_sel["nextOffset"])

            # 2) context_resolve & context_verify
            resolved = self.call(READ, {
                "action": "context_resolve",
                "target": self.targets["P"],
                "operation": "analyze",
                "selection_revision": sel_rev,
                "votes": {b_when: "yes"},
            })
            self.assertEqual(resolved["status"], "ok")
            self.assertEqual({s["skillId"] for s in resolved["selected"]}, {s_win, s_when})
            self.assertEqual(len(resolved["omitted"]), 7)

            verified = self.call(READ, {
                "action": "context_verify",
                "target": self.targets["P"],
                "operation": "analyze",
                "revision": sel_rev,
                "votes": {b_when: "yes"},
            })
            self.assertEqual(verified["status"], "ok")

            # 3) context_preview (lookup & change) + context_propose + context_receipt
            lookup_ref = self.call(READ, {
                "action": "context_preview",
                "audience": "owner",
                "lookup": {"kind": "context_skill", "id": s_when},
            })
            self.assertEqual(lookup_ref["status"], "reference")
            self.assertNotIn("body", lookup_ref)

            pair_change = {
                "action": "save_pair",
                "skill": {"title": "Perfumery Batch Check", "body": "Verify maceration dates and dilution notes."},
                "binding": {
                    "target": self.targets["Perf"],
                    "coverage": "subtree",
                    "operations": ["analyze"],
                    "purpose": "owner",
                    "match": "when",
                    "condition": "When reviewing perfumery batch stability",
                    "order": 150,
                },
            }
            preview = self.call(READ, {"action": "context_preview", "audience": "owner", "change": pair_change})
            self.assertEqual(preview["status"], "preview")
            prev_rev = preview["revision"]

            # without_personalization=True returns disabled without writing proposals.
            disabled_prop = self.call(WRITE, {
                "action": "context_propose",
                "audience": "owner",
                "revision": prev_rev,
                "request_id": str(uuid.uuid4()),
                "change": pair_change,
                "without_personalization": True,
            })
            self.assertEqual(disabled_prop, {"status": "disabled"})

            req_id = str(uuid.uuid4())
            proposed = self.call(WRITE, {
                "action": "context_propose",
                "audience": "owner",
                "revision": prev_rev,
                "request_id": req_id,
                "change": pair_change,
            })
            self.assertEqual(proposed["status"], "proposed")
            pid = proposed["proposalId"]

            # Persisted proposal event channel MUST be normalized to valid 'cli' so check & candidates stay healthy.
            detail = vault_api.context_owner_detail(self.vroot, pid, now=FIXED_NOW)
            self.assertEqual([ev["channel"] for ev in detail["events"]], ["cli"])

            check_out = run_cli_json(self.vroot, "personalization", "context", "check", "--stdin", data={}, json_flag=True)
            self.assertEqual(check_out["status"], "ok")
            self.assertEqual(vault_api.context_check(self.vroot)["status"], "ok")
            cand_after = self.call(READ, {"action": "context_candidates", "target": self.targets["P"], "operation": "analyze"})
            self.assertEqual(cand_after["status"], "ok")

            receipt = self.call(READ, {"action": "context_receipt", "request_id": req_id})
            self.assertEqual(receipt["status"], "proposed")
            self.assertEqual(receipt["requestId"], req_id)
            self.assertEqual(receipt["proposalId"], pid)

            # context_verify detects stale_revision after a live change.
            _seed_skill(self.vroot, "Revision Bumping Skill", "BUMP")
            stale_verify = self.call(READ, {
                "action": "context_verify",
                "target": self.targets["P"],
                "operation": "analyze",
                "selection_revision": sel_rev,
                "votes": {b_when: "no"},
            })
            self.assertEqual(stale_verify["status"], "stale_revision")

            # Strict rejection of owner-only actions on both tools.
            owner_only = ("accept", "reject", "save", "configure", "pause", "resume", "revoke", "restore", "reconcile", "forget")
            for action in owner_only:
                self.call(READ, {"action": action}, expect_error=True)
                self.call(WRITE, {
                    "action": action,
                    "audience": "owner",
                    "revision": prev_rev,
                    "request_id": str(uuid.uuid4()),
                    "change": pair_change,
                }, expect_error=True)

    def test_restricted_binding_and_server_instructions(self) -> None:
        # 1) SERVER_INSTRUCTIONS and initialize output include required guidance.
        init_res = self.server.handle_message(json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        }))
        assert init_res is not None
        instructions = init_res["result"]["instructions"]
        for needle in ("context_bundle", "record_get", "personalization_read", "KV-cache"):
            self.assertIn(needle, SERVER_INSTRUCTIONS)
            self.assertIn(needle, instructions)

        # 2) binding.restricted blocks personalization_read and personalization_manage.
        self.server.binding = SimpleNamespace(restricted=True, current=lambda: True)  # type: ignore[assignment]
        listed = self.server.handle_message(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}))
        assert listed is not None
        names = [t["name"] for t in listed["result"]["tools"]]
        self.assertNotIn(READ, names)
        self.assertNotIn(WRITE, names)
        self.assertEqual(names, ["record_get"])

        for tool_name, action in ((READ, "context_candidates"), (WRITE, "context_propose")):
            blocked = self.server.handle_message(json.dumps({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": {"action": action}},
            }))
            assert blocked is not None
            self.assertEqual(blocked["error"]["code"], -32601)
            self.assertEqual(self.call(tool_name, {"action": action}, expect_error=True), "Method not found")


if __name__ == "__main__":
    unittest.main()
