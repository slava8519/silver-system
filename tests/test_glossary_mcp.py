"""MCP schema, Gateway catalog, and tool_registry dispatch tests for Glossary."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import patch
import uuid

from second_brain import mcp_server
from second_brain.gateway import catalog
from second_brain.vault import api as vault_api

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture

READ = "personalization_read"
WRITE = "personalization_manage"


class GlossaryMCPTests(MCPServerFixture):
    def setUp(self) -> None:
        super().setUp()
        self.server = mcp_server.SecondBrainMCPServer(self.root)
        self.addCleanup(self.server.close)
        self.call = self._call_helper(self.server)

    def test_schemas_annotations_and_gateway_local_tools(self) -> None:
        tools = {t["name"]: t for t in mcp_server.tool_definitions()}
        self.assertIn(READ, catalog.LOCAL_TOOLS)
        self.assertIn(WRITE, catalog.LOCAL_TOOLS)

        read_tool = tools[READ]
        write_tool = tools[WRITE]
        self.assertIs(read_tool["inputSchema"]["additionalProperties"], False)
        self.assertIs(write_tool["inputSchema"]["additionalProperties"], False)
        self.assertEqual(
            read_tool["inputSchema"]["properties"]["action"]["enum"],
            [
                "lookup", "search", "preview", "receipt",
                "context_candidates", "context_resolve", "context_verify", "context_preview", "context_receipt",
            ],
        )
        self.assertEqual(write_tool["inputSchema"]["properties"]["action"]["enum"], ["propose", "context_propose"])

        self.assertTrue(read_tool["annotations"]["readOnlyHint"])
        self.assertFalse(read_tool["annotations"]["destructiveHint"])
        self.assertTrue(read_tool["annotations"]["idempotentHint"])
        self.assertFalse(read_tool["annotations"]["openWorldHint"])
        self.assertFalse(write_tool["annotations"]["readOnlyHint"])
        self.assertFalse(write_tool["annotations"]["destructiveHint"])
        self.assertFalse(write_tool["annotations"]["openWorldHint"])

    def test_dispatch_routes_to_vault_api_glossary_and_blocks_owner_mutations(self) -> None:
        rid = str(uuid.uuid4())
        rev = "a" * 64
        seen: list[tuple[str, Any]] = []

        def fake_lookup(_root: Path, payload: dict[str, Any]) -> dict[str, Any]:
            seen.append(("lookup", payload))
            return {"status": "ok", "revision": rev, "dataOnly": True, "matches": [], "unknown": payload["terms"]}

        def fake_search(_root: Path, payload: dict[str, Any]) -> dict[str, Any]:
            seen.append(("search", payload))
            return {"status": "ok", "items": [], "total": 0, "nextOffset": None, "dataOnly": True}

        def fake_preview(_root: Path, payload: dict[str, Any]) -> dict[str, Any]:
            seen.append(("preview", payload))
            return {"status": "preview", "revision": rev, "dataOnly": True, "conflicts": [], "change": payload["change"]}

        def fake_propose(_root: Path, payload: dict[str, Any], *, channel: str = "mcp") -> dict[str, Any]:
            seen.append(("propose", (payload, channel)))
            return {"status": "proposed", "id": str(uuid.uuid4()), "revision": rev, "deduplicated": False}

        def fake_receipt(_root: Path, payload: dict[str, Any]) -> dict[str, Any]:
            seen.append(("receipt", payload))
            return {"status": "proposed", "id": str(uuid.uuid4()), "revision": rev, "requestId": payload["requestId"]}

        with (
            patch.object(vault_api, "glossary_lookup", fake_lookup, create=True),
            patch.object(vault_api, "glossary_search", fake_search, create=True),
            patch.object(vault_api, "glossary_preview", fake_preview, create=True),
            patch.object(vault_api, "glossary_propose", fake_propose, create=True),
            patch.object(vault_api, "glossary_receipt", fake_receipt, create=True),
        ):
            res_lookup = self.call(READ, {"action": "lookup", "terms": ["РГ"], "direction_id": "it", "include_proposed": True})
            self.assertTrue(res_lookup["dataOnly"])

            res_search = self.call(READ, {"action": "search", "query": "Iso", "scope": "direction", "scope_id": "perf", "status": "active", "limit": 10, "offset": 0})
            self.assertTrue(res_search["dataOnly"])
            change = {"action": "save_term", "term": "Release Gate", "definition": "Контроль релиза", "scope": "vault"}
            res_preview = self.call(READ, {"action": "preview", "audience": "owner", "change": change})
            self.assertTrue(res_preview["dataOnly"])
            self.call(WRITE, {"action": "propose", "audience": "owner", "revision": rev, "request_id": rid, "change": change})
            self.call(READ, {"action": "receipt", "request_id": rid})

            # Owner-only actions and P5 actions are rejected on both tools.
            for action in ("resolve", "save", "accept", "merge_alias", "archive", "restore", "reconcile", "forget", "configure"):
                self.call(READ, {"action": action}, expect_error=True)
                self.call(WRITE, {"action": action, "audience": "owner", "revision": rev, "request_id": rid, "change": change}, expect_error=True)

            # Unknown top-level fields and wrong action/parameter combinations are rejected.
            self.call(READ, {"action": "lookup", "terms": ["x"], "query": "wrong"}, expect_error=True)
            self.call(READ, {"action": "propose", "audience": "owner", "change": change}, expect_error=True)
            self.call(WRITE, {"action": "preview", "audience": "owner", "revision": rev, "request_id": rid, "change": change}, expect_error=True)

        self.assertEqual(seen[0], ("lookup", {"terms": ["РГ"], "directionId": "it", "includeProposed": True}))
        self.assertEqual(seen[1], ("search", {"query": "Iso", "scope": "direction", "scopeId": "perf", "status": "active", "limit": 10, "offset": 0}))
        self.assertEqual(seen[2], ("preview", {"audience": "owner", "change": change}))
        self.assertEqual(seen[3], ("propose", ({"audience": "owner", "revision": rev, "requestId": rid, "change": change}, "mcp")))
        self.assertEqual(seen[4], ("receipt", {"audience": "owner", "requestId": rid}))

    def test_restricted_gateway_blocks_personalization_tools(self) -> None:
        self.server.binding = SimpleNamespace(restricted=True, current=lambda: True)  # type: ignore[assignment]
        tools_msg = self.server.handle_message(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
        assert tools_msg is not None
        self.assertEqual([t["name"] for t in tools_msg["result"]["tools"]], ["record_get"])
        for tool_name in (READ, WRITE):
            call_msg = self.server.handle_message(
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool_name, "arguments": {"action": "lookup"}}})
            )
            assert call_msg is not None
            self.assertEqual(call_msg["error"]["code"], -32601)
            self.assertEqual(self.call(tool_name, {}, expect_error=True), "Method not found")

    def test_real_vault_read_and_propose_return_data_only(self) -> None:
        rev0 = vault_api.glossary_owner_view(self.root)["revision"]
        vault_api.glossary_owner_apply(self.root, {
            "action": "save", "term": "Release Gate", "aliases": ["РГ"], "definition": "Контроль.", "scope": "vault",
        }, rev0)
        lu = self.call(READ, {"action": "lookup", "terms": ["РГ"]})
        sr = self.call(READ, {"action": "search", "query": "Release", "status": "active"})
        pv = self.call(READ, {"action": "preview", "audience": "owner", "change": {"action": "save_term", "term": "Canary", "definition": "Percent rollout.", "scope": "vault"}})
        pr = self.call(WRITE, {"action": "propose", "audience": "owner", "revision": pv["revision"], "request_id": str(uuid.uuid4()), "change": pv["change"]})
        for out in (lu, sr, pv, pr):
            self.assertTrue(out["dataOnly"], out)


if __name__ == "__main__":
    unittest.main()
