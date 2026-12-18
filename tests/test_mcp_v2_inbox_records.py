"""MCP v2 parity tests for inbox card_questions and record_write append/bodyMatches."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from second_brain import mcp_server
from second_brain.core import storage
from second_brain.interfaces.cli import runner

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class MCPV2InboxRecordsTests(MCPServerFixture):
    def setUp(self) -> None:
        super().setUp()
        self.server = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(self.server.close)
        self.call = self._call_helper(self.server)
        self.parser = runner.command_line()

    def cli(self, *args: str) -> dict[str, Any]:
        result = runner.run(self.parser.parse_args(["--vault", str(self.root), "--json", *args]))
        assert isinstance(result, dict)
        return result

    def test_inbox_card_questions_and_include_cards_default_true(self) -> None:
        area = self.call("record_write", {"action": "create", "type": "direction", "title": "Home", "request_id": "d-home"})
        n1 = self.call(
            "record_write",
            {"action": "create", "type": "note", "title": "Diary", "direction": area["id"],
             "body": "Key is in the blue pouch.", "request_id": "n1"},
        )
        n2 = self.call(
            "record_write",
            {"action": "create", "type": "note", "title": "Packing", "direction": area["id"],
             "body": "Key moved to the red pouch.", "request_id": "n2"},
        )
        g1 = self.call("record_get", {"id": n1["id"]})
        g2 = self.call("record_get", {"id": n2["id"]})
        src1 = {"id": n1["id"], "revision": g1["revision"], "line": g1["body_start"], "quote": "Key is in the blue pouch."}
        src2 = {"id": n2["id"], "revision": g2["revision"], "line": g2["body_start"], "quote": "Key moved to the red pouch."}

        # inbox_read must reject ask=True (mutating).
        self.call(
            "inbox_read",
            {"action": "triage", "ask": True, "reason": "Where is the key?", "sources": [src1, src2]},
            expect_error=True,
        )

        # inbox_manage(action="triage", ask=True) creates a card_question.
        asked = self.call(
            "inbox_manage",
            {"action": "triage", "ask": True, "reason": "Where is the key?", "sources": [src1, src2]},
        )
        self.assertEqual(asked["kind"], "card_question")
        self.assertTrue(asked["id"].startswith("card-"))

        # include_cards defaults to True on both triage and new.
        triage_default = self.call("inbox_read", {"action": "triage"})
        self.assertEqual(triage_default["total"], 1)
        self.assertEqual(triage_default["items"][0]["id"], asked["id"])
        self.assertEqual(self.call("inbox_read", {"action": "triage", "include_cards": False})["total"], 0)
        self.assertEqual(triage_default, self.cli("inbox-triage"))

        # resolve for card-* requires owner_confirmed=True at MCP layer without passing it to CardQuestions.owner().
        self.call(
            "inbox_manage",
            {"action": "resolve", "id": asked["id"], "revision": asked["revision"], "clarification": "Moved to red."},
            expect_error=True,
        )
        resolved_q = self.call(
            "inbox_manage",
            {
                "action": "resolve", "id": asked["id"], "revision": asked["revision"],
                "clarification": "Append update to Diary.", "owner_confirmed": True,
                "change": {"action": "append", "target": n1["id"], "value": "Key moved to the red pouch."},
            },
        )
        self.assertEqual(resolved_q["status"], "ready")

        # inbox_read(action="new") includes ready card_question by default.
        new_default = self.call("inbox_read", {"action": "new"})
        self.assertEqual(new_default["total"], 1)
        self.assertEqual(new_default["items"][0]["id"], asked["id"])
        self.assertEqual(self.call("inbox_read", {"action": "new", "include_cards": False})["total"], 0)
        self.assertEqual(new_default["items"][0]["revision"], self.cli("inbox-new")["items"][0]["revision"])

        # Apply the approved card_question via inbox_manage(action="apply", card_question=...).
        applied = self.call(
            "inbox_manage",
            {
                "action": "apply", "card_question": asked["id"], "revision": resolved_q["revision"],
                "card_action": "append", "target": n1["id"], "source": n2["id"],
                "text": "Key moved to the red pouch.",
            },
        )
        self.assertEqual(applied["status"], "resolved")
        self.assertEqual(self.call("inbox_read", {"action": "new"})["total"], 0)
        resolved_list = self.call("inbox_read", {"action": "triage", "resolved": True})
        self.assertEqual(resolved_list["total"], 1)
        self.assertEqual(resolved_list["items"][0]["id"], asked["id"])

    def test_record_write_append_and_body_matches_parity(self) -> None:
        note = self.call(
            "record_write",
            {
                "action": "create", "type": "note", "title": "Field Log",
                "body": "Line one.\n", "request_id": "log-1",
            },
        )
        self.assertTrue(note["bodyMatches"])

        # append is rejected on create and when combined with other fields on edit.
        self.call(
            "record_write",
            {"action": "create", "type": "note", "title": "Bad", "append": "Nope"},
            expect_error=True,
        )
        self.call(
            "record_write",
            {"action": "edit", "id": note["id"], "revision": note["revision"], "append": "Line two.", "title": "Other"},
            expect_error=True,
        )
        self.call(
            "record_write",
            {"action": "edit", "id": note["id"], "revision": note["revision"], "append": "Line two.", "body": "Body"},
            expect_error=True,
        )

        # append on edit appends one paragraph and returns changed/line matching CLI.
        appended = self.call(
            "record_write",
            {"action": "edit", "id": note["id"], "revision": note["revision"], "append": "Line two."},
        )
        self.assertTrue(appended["changed"])
        self.assertIsInstance(appended["line"], int)

        # Exact repeat returns changed=False.
        repeated = self.call(
            "record_write",
            {"action": "edit", "id": note["id"], "revision": appended["revision"], "append": "Line two."},
        )
        self.assertFalse(repeated["changed"])

        # Replay of original create request after edit returns bodyMatches=False (matching CLI runner).
        replay = self.call(
            "record_write",
            {
                "action": "create", "type": "note", "title": "Field Log",
                "body": "Line one.\n", "request_id": "log-1",
            },
        )
        cli_replay = self.cli("create", "note", "Field Log", "--body", "Line one.\n", "--request-id", "log-1")
        self.assertFalse(replay["bodyMatches"])
        self.assertEqual(replay["bodyMatches"], cli_replay["bodyMatches"])

        # Edit with explicit body returns bodyMatches=True.
        rewritten = self.call(
            "record_write",
            {"action": "edit", "id": note["id"], "revision": repeated["revision"], "body": "Replaced.\n"},
        )
        self.assertTrue(rewritten["bodyMatches"])
