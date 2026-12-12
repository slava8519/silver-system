"""Exercise the portable MCP catalog script on local synthetic files only."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".agents/skills/brain-environment/scripts/catalog.py"
PRIVATE = "ПРИМЕР закрытого поля, https://example.invalid"


SERVER = r"""
import json, os, sys, time

mode, log = sys.argv[1:]
modern = mode.startswith("modern")
assert "OTHER_CREDENTIAL" not in os.environ
assert os.getenv("ALLOW_ME") == "explicit"
assert os.getenv("PATH")
secret = "private-marker"
print(secret, file=sys.stderr)

def reply(**items):
    print(json.dumps(dict(jsonrpc="2.0", **items)), flush=True)

with open(log, "w", encoding="utf-8") as audit:
    print(os.getpid(), file=audit, flush=True)
    for line in sys.stdin:
        message = json.loads(line)
        name = message["method"]
        print(name, file=audit, flush=True)
        assert message["jsonrpc"] == "2.0"
        if name == "server/discover":
            metadata = message["params"]["_meta"]
            assert metadata["io.modelcontextprotocol/protocolVersion"] == "2026-07-28"
            assert metadata["io.modelcontextprotocol/clientCapabilities"] == {}
            if mode == "silent":
                continue
            if mode == "modern-reject":
                reply(id=message["id"], error={"code": -32022, "message": secret,
                                               "data": {"supported": ["2027-01-01", "2025-11-25"]}})
            elif modern:
                supported = ["2027-01-01"] if mode == "modern-unsupported" else ["2026-07-28"]
                reply(id=message["id"], result=dict(resultType="complete", supportedVersions=supported,
                                                    capabilities={"tools": {}}, cacheScope="private", ttlMs=10))
            else:
                reply(id=message["id"], error={"code": -32602, "message": secret})
        elif name == "initialize":
            assert not modern
            caps = {} if mode == "no-tools" else {"tools": {}}
            proto = secret if mode == "unknown" else "2025-03-26"
            reply(id=message["id"], result=dict(protocolVersion=proto, capabilities=caps,
                                                instructions=secret, serverInfo=dict(name=secret, version="1")))
        elif name == "notifications/initialized":
            assert "id" not in message
        else:
            assert name == "tools/list"
            if modern:
                assert message["params"].pop("_meta") == metadata
            if mode == "oversize":
                print("x" * (5 * 1024 * 1024))
                break
            if mode == "nested":
                reply(id=1, method="sampling/createMessage", params=dict(prompt=secret))
                break
            if mode == "error":
                reply(id=message["id"], error={"code": -1, "message": secret})
                break
            if mode == "hang":
                time.sleep(20)
            reply(method="notifications/message", params=dict(data=secret))
            second = message["params"] == {"cursor": "page-two"}
            assert second or message["params"] == {}
            tool = dict(name="read" if not second or mode == "duplicate" else "write",
                        inputSchema=dict(type="object", description="keep input schema"),
                        outputSchema=dict(type="object", description="keep output schema"),
                        annotations=dict(title=secret, readOnlyHint=not second, destructiveHint=second),
                        description=secret, command=secret, title=secret)
            result = dict(tools=[tool])
            if modern:
                result["resultType"] = "input_required" if mode == "modern-input" else "complete"
            if not second or mode == "repeat":
                result["nextCursor"] = "page-two"
            if mode == "slow-pages":
                time.sleep(0.35)
            reply(id=message["id"], result=result)
    print("eof", file=audit, flush=True)
"""


class EnvironmentDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.log = self.root / "methods"
        self.server = self.root / "server with spaces.py"
        self.server.write_text(SERVER, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("catalog_for_test", SCRIPT)
        assert spec is not None and spec.loader is not None
        self.catalog = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.catalog)

    def discover(self, mode: str, timeout: float = 4) -> dict[str, Any]:
        args = ["-I", "-B", "-u", str(self.server), mode, str(self.log)]
        with patch.dict(os.environ, {"OTHER_CREDENTIAL": "never pass"}):
            report: dict[str, Any] = self.catalog.discover_stdio(sys.executable, args, {"ALLOW_ME": "explicit"}, timeout)
        return report

    def test_only_lists_tools_and_keeps_schemas_without_free_text(self) -> None:
        report = self.discover("ok")
        methods = self.log.read_text().splitlines()[1:]
        self.assertEqual(methods, ["server/discover", "initialize", "notifications/initialized",
                                   "tools/list", "tools/list", "eof"])
        self.assertNotIn("private-marker", json.dumps(report))
        self.assertEqual(list(report), ["tools"])
        first, second = report["tools"]
        self.assertEqual((first["name"], second["name"]), ("read", "write"))
        self.assertEqual(first["inputSchema"]["description"], "keep input schema")
        self.assertEqual(first["outputSchema"]["description"], "keep output schema")
        self.assertEqual(second["annotations"], {"readOnlyHint": False, "destructiveHint": True})

    def test_modern_metadata_on_every_page_and_no_legacy_downgrade(self) -> None:
        modern = self.discover("modern")
        self.assertEqual(self.log.read_text().splitlines()[1:], ["server/discover", "tools/list", "tools/list", "eof"])
        self.assertEqual(self.discover("silent", timeout=1.5), modern)
        self.assertIn("notifications/initialized", self.log.read_text())
        for mode in ("modern-unsupported", "modern-reject", "modern-input"):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                self.discover(mode)
            self.assertNotIn("initialize", self.log.read_text())

    def test_never_returns_a_partial_catalog_or_server_error_content(self) -> None:
        for mode in ("error", "nested", "no-tools", "unknown", "duplicate", "repeat", "oversize"):
            with self.subTest(mode=mode), self.assertRaises(ValueError) as error:
                self.discover(mode)
            self.assertNotIn("private-marker", str(error.exception))
            self.assertNotIn("tools/call", self.log.read_text())
        with self.assertRaises(ValueError) as error:
            self.catalog.discover_stdio(str(self.root / "private-marker"), [], {})
        self.assertNotIn("private-marker", str(error.exception))

    def test_deadline_is_cumulative_and_reaps_the_server(self) -> None:
        for mode in ("hang", "slow-pages"):
            start = time.monotonic()
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "timed out"):
                self.discover(mode, timeout=0.6)
            self.assertLess(time.monotonic() - start, 3)
            if os.name == "posix":
                pid = int(self.log.read_text().splitlines()[0])
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)


class EnvironmentCatalogTests(unittest.TestCase):
    def setUp(self) -> None:
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.script = Path(shutil.copyfile(SCRIPT, self.root / "catalog.py"))
        schema = {
            "inputSchema": {"type": "object", "required": ["key"], "properties": {
                "key": {"type": "string", "default": PRIVATE},
                "revision": {"type": "integer", "minimum": 1, "description": PRIVATE}}},
            "outputSchema": {"type": "object", "properties": {
                "payload": {"type": "string", "examples": [PRIVATE]}}},
        }
        self.tool: dict[str, Any] = dict(schema, name="document_get", description=PRIVATE,
                                         annotations={"readOnlyHint": True})
        self.catalog: dict[str, Any] = {"docs": {"jsonrpc": "2.0", "id": 8, "result": {"tools": [self.tool]}}}
        digest = sha256(json.dumps(schema, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())
        self.spec = dict(source="docs", tool="document_get", params={"id": "key"}, sha256=digest.hexdigest())
        self.profile: dict[str, Any] = dict(environment="trip-lab", operations={"document": self.spec})

    def cli(self, command: str, *args: str, code: int = 0, raw: str | None = None) -> dict[str, Any]:
        catalog = self.root / "catalog.json"
        profile = self.root / "profile.json"
        catalog.write_text(json.dumps(self.catalog) if raw is None else raw, encoding="utf-8")
        profile.write_text(json.dumps(self.profile), encoding="utf-8")
        before = (catalog.read_bytes(), profile.read_bytes())
        inputs = [str(profile)] if command == "check" else []
        result = subprocess.run([sys.executable, "-I", str(self.script), command, *inputs, str(catalog), *args],
                                cwd=self.root, capture_output=True, encoding="utf-8", timeout=10)
        self.assertEqual((catalog.read_bytes(), profile.read_bytes()), before)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("example.invalid", result.stdout + result.stderr)
        if code == 2:
            self.assertEqual(result.stdout, "")
            return {}
        report: dict[str, Any] = json.loads(result.stdout)
        self.assertNotIn(PRIVATE, json.dumps(report, ensure_ascii=False))
        self.assertEqual(report["complete"], code == 0)
        return report

    def test_discovery_only_emits_compact_fields_and_schema_hash(self) -> None:
        item, = self.cli("inspect")["tools"]
        self.assertEqual(item, {"source": "docs", "tool": "document_get", "fields": ["key", "revision"],
                                "required": ["key"], "sha256": self.spec["sha256"],
                                "readOnlyHint": True, "destructiveHint": None})
        self.assertLess(len(json.dumps(item)), 320)
        self.tool.pop("annotations")
        self.tool["description"] = "Unauthoritative tool description"
        self.assertIsNone(self.cli("inspect")["tools"][0]["readOnlyHint"])
        self.assertEqual(self.cli("check", "--environment", "trip-lab")["operations"]["document"],
                         {"status": "доступна", "sha256": self.spec["sha256"]})
        wrong = self.cli("check", "--environment", "trip-lab-extra", code=1)
        self.assertEqual((wrong["reason"], wrong["operations"]), ("environment_mismatch", {}))

    def test_schema_or_source_drift_only_blocks_affected_operations(self) -> None:
        self.catalog["catalog"] = {"tools": [deepcopy(self.tool)]}
        self.profile["operations"]["batch"] = dict(self.spec, source="catalog")
        self.cli("check")
        self.tool["inputSchema"]["properties"]["revision"]["minimum"] = 2
        report = self.cli("check", code=1)["operations"]
        self.assertEqual(report["document"]["reason"], "schema_changed")
        self.assertEqual(report["batch"]["status"], "доступна")
        self.spec["sha256"] = report["document"]["sha256"]
        self.cli("check")
        self.tool["outputSchema"]["properties"]["payload"]["type"] = "integer"
        self.assertEqual(self.cli("check", code=1)["operations"]["document"]["reason"], "schema_changed")
        self.catalog.pop("docs")
        self.assertEqual(self.cli("check", code=1)["operations"]["document"]["reason"], "source_missing")

    def test_unavailable_ambiguous_and_incomplete_sources(self) -> None:
        page = {"tools": [self.tool]}
        cases = [
            (dict(page, nextCursor=PRIVATE), "catalog_incomplete"),
            ({"tools": [dict(self.tool, inputSchema={"type": "object", "properties": {"key": 123}})]},
             "invalid_input_schema"),
            (dict(result=page, error={"message": PRIVATE}), "catalog_incomplete"),
            (dict(page, truncated=True), "catalog_incomplete"),
            ({"tools": [self.tool, self.tool]}, "ambiguous_tool"),
            ({"tools": []}, "tool_missing"),
            ({"tools": [dict(self.tool, annotations={"readOnlyHint": False})]}, "read_only_conflict"),
            ({"tools": [dict(self.tool, annotations={"destructiveHint": True})]}, "read_only_conflict"),
            ({"tools": [dict(self.tool, annotations={"destructiveHint": PRIVATE})]}, "read_only_conflict"),
            ({"tools": [dict(self.tool, name=PRIVATE)]}, "catalog_incomplete"),
        ]
        for entry, reason in cases:
            with self.subTest(reason=reason):
                self.catalog["docs"] = entry
                self.cli("inspect", code=1)
                self.assertEqual(self.cli("check", code=1)["operations"]["document"]["reason"], reason)

    def test_rejects_bad_bindings_and_requires_manual_pinning(self) -> None:
        for params in ({}, {"id": "absent"}, {"id": "key", "other": "key"}):
            self.spec["params"] = params
            self.assertEqual(self.cli("check", code=1)["operations"]["document"]["reason"], "parameter_mismatch")
        self.spec.update(params={"id": "key"}, sha256="")
        discovery = self.cli("check", code=1)["operations"]["document"]
        self.assertEqual(discovery["reason"], "schema_changed")
        self.assertEqual(discovery["sha256"], self.cli("inspect")["tools"][0]["sha256"])

    def test_nested_schema_redaction_and_invalid_json(self) -> None:
        self.tool["inputSchema"]["properties"][PRIVATE] = {}
        self.assertEqual(self.cli("inspect", code=1)["tools"][0]["reason"], "invalid_input_schema")
        self.cli("check", code=2, raw='{"docs": {}, "docs": {}}')
        self.cli("inspect", code=2, raw='{"docs": {"tools": [NaN]}}')
        self.cli("inspect", code=2, raw=PRIVATE)
        self.cli("inspect", code=2, raw=json.dumps({PRIVATE: {"tools": []}}))

    def test_page_and_source_selection_for_mixed_directions(self) -> None:
        self.catalog["it"] = {"tools": [dict(self.tool, name="query_metrics")]}
        self.catalog["perfumery"] = {"tools": [dict(self.tool, name="batch_get")]}
        first = self.cli("inspect", "--limit", "2", code=1)
        self.assertEqual((first["total"], first["nextOffset"]), (3, 2))
        last = self.cli("inspect", "--offset", str(first["nextOffset"]))
        self.assertEqual([t["source"] for t in first["tools"] + last["tools"]], ["docs", "it", "perfumery"])
        by_name = self.cli("inspect", "--source", "perfumery", "--tool", "batch_get")
        detailed, = by_name["tools"]
        self.assertEqual(detailed, dict(last["tools"][0], hasOutputSchema=True, parameters={
            "key": {"types": ["string"], "hasDefault": True},
            "revision": {"types": ["integer"], "hasDefault": False}}))
        self.cli("inspect", "--source", "it", "--tool", "batch_get", code=1)
        self.cli("inspect", "--limit", "0", code=2)
