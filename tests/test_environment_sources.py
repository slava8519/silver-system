"""Small, line-addressable MCP lookups within ordinary environment notes."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest import TestCase
from unittest.mock import patch

from examples.analyst_vault import generate
from second_brain.core import storage
from second_brain.core.api import parse_note
from second_brain.mcp_server import SecondBrainMCPServer, tool_definitions
from second_brain.vault.api import Workspace


class EnvironmentSourceTests(TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "Portable vault"
        self.ids = generate(self.root)
        self.server = SecondBrainMCPServer(self.root)
        self.addCleanup(self.server.close)
        self.workspace = Workspace(self.root)

    def call(self, *, reject: bool = False, **args: Any) -> dict[str, Any]:
        response = self.server.call_tool("record_get", args)
        self.assertEqual(response["isError"], reject, response)
        if reject:
            self.assertNotIn("structuredContent", response)
            self.assertNotIn("secret", response["content"][0]["text"])
            return {}
        data: dict[str, Any] = response["structuredContent"]
        self.assertEqual(data, json.loads(response["content"][0]["text"]))
        if "source_key" in args:
            self.assertLessEqual(len(response["content"][0]["text"].encode("utf-8")), 8800)
            self.assertNotIn("secret", response["content"][0]["text"])
            self.assertLessEqual(set(data), {
                "id", "sourceKey", "path", "revision", "items", "warnings", "warningTotal",
                "total", "totalMatching", "offset", "nextOffset", "truncated", "budgetTruncated",
            })
        return data

    def note(self, lines: str, *, aliases: tuple[str, ...] = ("environment/v1",)) -> str:
        record = self.workspace.create_record({
            "type": "note", "title": "Environment", "aliases": list(aliases),
            "body": "## Purpose\nsecret purpose\n## Scope\nsecret scope\n## Sources\n" + lines,
        })
        return str(record["id"])

    def test_exact_lookup_across_directions_preserves_citations_and_other_views(self) -> None:
        for environment, key, instance, resource in (
            ("shop-lab", "metrics-lab", "Shop", "delivery-flow"),
            ("trip-lab", "Travel.Calendar", "Путешествия", "Брони"),
            ("scent-lab", "trial_log", "Журнал", "F03"),
        ):
            with self.subTest(environment=environment):
                identifier = self.ids["environments"][environment]
                card = self.call(id=identifier)
                declaration = "" if key == "metrics-lab" else f"* MCP: {key}\n"
                row = f"- context: {key} |   {instance}  | {resource} | current | 2024-02-29 | Проверка"
                lines = (row + "\n" + declaration + "- mcp: alternate\n"
                         "- context: alternate | secret | hidden | current | 2024-02-29 | secret\n")
                body = card["body"].replace("## Источники\n", "## Источники\n" + lines)
                saved = self.server.call_tool("record_write", {
                    "action": "edit", "id": identifier, "revision": card["revision"], "body": body,
                })["structuredContent"]
                with patch.object(storage, "read_record", wraps=storage.read_record) as reads:
                    result = self.call(id=identifier, source_key=key)
                self.assertEqual({call.args[0] for call in reads.call_args_list}, {self.root / card["path"]})
                self.assertEqual(result["id"], identifier)
                self.assertEqual(result["sourceKey"], key)
                self.assertEqual(result["revision"], saved["revision"])
                self.assertEqual(result["path"], card["path"])
                self.assertFalse(result["warnings"])
                number = card["body_start"] + body.splitlines().index(row)
                self.assertEqual(result["items"], [dict(source=key, instance=instance, resource=resource,
                                                        status="current", checked="2024-02-29", purpose="Проверка",
                                                        line=number)])
                verified = self.server.call_tool("read_lines", {
                    "path": result["path"], "start": number, "end": number, "numbered": False,
                })["structuredContent"]
                self.assertEqual(verified["text"], row)
                self.assertEqual(self.call(id=identifier)["body"], body)
                self.assertNotIn("body", self.call(id=identifier, brief=True))
                self.assertIn(identifier, {row["id"] for row in self.call(type="note", match=environment)["items"]})

    def test_source_key_boundaries_match_the_editor(self) -> None:
        cases = Path(__file__).with_name("environment-source-keys.json")
        for line, expected in json.loads(cases.read_text(encoding="utf-8")):
            with self.subTest(line=ascii(line)):
                details = parse_note("environment", "## Sources\n" + line)
                self.assertEqual(details.sources.keys, [expected] if expected else [])
        identifier = self.note(
            "- mcp: metrics\u00a0— Shop\n"
            "- context: metrics | North | sales | candidate | - | Orders\n"
            "- context: metrics | West | sales | candidate | - | Orders\n"
        )
        result = self.call(id=identifier, source_key="metrics")
        self.assertEqual(result["warnings"], [])
        self.assertEqual([row["instance"] for row in result["items"]], ["North", "West"])

    def test_only_direct_visible_declarations_and_rows_are_used(self) -> None:
        valid = "- context: test | demo | one | candidate | - | why"
        hidden = "- mcp: hidden\n" + valid
        identifier = self.note(
            "- mcp: test\n- mcp: empty\n" + valid + "\n"
            f"~~~\n{hidden}\n~~~\n<!--\n{hidden}\n-->\n%%\n{hidden}\n%%\n"
            f"  - mcp: hidden\n  {valid}\n> {valid}\n    {valid}\n"
            f"### Nested\n{hidden}\n## Other\n{hidden}\n"
        )
        result = self.call(id=identifier, source_key="test")
        self.assertEqual(result["totalMatching"], 1)
        self.assertEqual(result["items"][0]["checked"], "-")
        self.assertFalse(result["warnings"])
        self.assertEqual(self.call(id=identifier, source_key="empty")["items"], [])
        self.call(id=identifier, source_key="hidden", reject=True)
        repeated = self.note(f"- mcp: test\n{valid}\n## Источники\n- mcp: test\n{valid}")
        self.call(id=repeated, source_key="test", reject=True)
        card: Any = self.workspace.record_view(repeated)["environment"]
        self.assertEqual(card["sourceContexts"], [])
        self.assertEqual(card["sourceKeys"], [])
        self.assertTrue(card["warnings"])

    def test_unicode_separators_never_declare_rows_or_shift_read_lines_citations(self) -> None:
        good = "- context: test | demo | one | candidate | - | why"
        for sep in ("\u2028", "\u2029", "\u0085", "\v"):
            identifier = self.note(
                f"manual{sep}- mcp: ghost{sep}- context: ghost | A | ref | current | 2024-01-02 | detail\n"
                f"- mcp: test\n{good.replace('one','broken')}{sep}suffix\n{good}"
            )
            self.call(reject=True, id=identifier, source_key="ghost")
            result = self.call(id=identifier, source_key="test")
            item, = result["items"]
            self.assertEqual(item["resource"], "one")
            self.assertEqual(result["warningTotal"], 1)
            line = self.server.call_tool("read_lines", dict(
                path=result["path"], start=item["line"], end=item["line"], numbered=False))
            self.assertEqual(line["structuredContent"]["text"], good)

    def test_malformed_and_ambiguous_rows_cannot_appear_current(self) -> None:
        def row(resource: str, value: str, key: str = "sample") -> str:
            return f"- context: {key} | Instance | {resource} | {value}\n"

        current = "current | 2026-01-03 | secret"
        identifier = self.note(
            "- mcp: sample\n"
            + row("first", current) + row("first", "retired | - | Old")
            + row("second", current) + row("second", current)
            + row("third", current) + row("third", "current | - | Bad")
            + row("orphan", current, "other")
            + row("bad-status", "live | - | Why")
            + row("bad-date", "current | 2026-02-29 | Why")
            + row("missing", "current | - | Why")
            + row("pipe", "candidate | - | Wrong|format")
            + row("short", "current | 2026-03-05")
            + row("too-long", "retired | - | " + "x" * 321)
            + row("x" * 161, current)
            + row("old", "retired | - | Archive")
        )
        result = self.call(id=identifier, source_key="sample")
        self.assertEqual([item["resource"] for item in result["items"]], ["old"])
        self.assertEqual((len(result["warnings"]), result["warningTotal"]), (5, 11))
        self.assertNotIn("other", json.dumps(result))

    def test_unicode_budget_and_limit_resume_at_first_unreturned_row(self) -> None:
        source = "x" * 96
        rows = [f"- context: {source} | {'🌿' * 100} | {i:03d}{'🌿' * 157} | candidate | - | {'🌿' * 320}"
                for i in range(12)]
        identifier = self.note(f"- mcp: {source}\n" + "\n".join(rows))
        args: dict[str, Any] = {"id": identifier, "source_key": source}
        first = self.call(**args, limit=1)
        self.assertEqual(first["nextOffset"], 1)
        items = first["items"]
        for _ in range(len(rows)):
            result = self.call(**args, offset=len(items), limit=100)
            self.assertEqual(result["totalMatching"], len(rows))
            items.extend(result["items"])
            if not result["truncated"]:
                self.assertNotIn("nextOffset", result)
                break
            self.assertTrue(result["budgetTruncated"])
            self.assertEqual(result["nextOffset"], len(items))
        self.assertEqual([int(item["resource"][:3]) for item in items], list(range(len(rows))))
        self.assertTrue(all(item["purpose"] == "🌿" * 320 for item in items))
        beyond = self.call(**args, offset=100)
        self.assertEqual(beyond["total"], 0)
        self.assertFalse(beyond["truncated"])

    def test_wrong_role_ambiguous_identity_and_incompatible_arguments_fail_closed(self) -> None:
        source = "sample"
        lines = "- mcp: sample\n- context: sample | one | doc | current | 2026-12-01 | secret"
        identifier = self.note(lines)
        correct: dict[str, Any] = {"id": identifier, "source_key": source}
        schema = next(tool["inputSchema"] for tool in tool_definitions() if tool["name"] == "record_get")
        self.assertEqual(schema["properties"]["source_key"]["maxLength"], 96)
        self.assertFalse(schema["additionalProperties"])
        for bad in ({"sourceKey": source, "id": identifier}, {"source_key": source},
                    {"id": identifier, "bogus": 1}, {"unknown": True}):
            self.call(**bad, reject=True)
        for changes in ({"type": "note"}, {"match": source}, {"direction": "x"}, {"brief": False}, {"extra": 1},
                        {"limit": 0}, {"limit": 101}, {"limit": None}, {"offset": -1}, {"offset": False},
                        {"source_key": None}, {"source_key": "Sample"}, {"source_key": "sample "},
                        {"id": "Environment"}, {"id": self.ids["directions"]["it"]}):
            self.call(**{**correct, **changes}, reject=True)
        for aliases in ((), ("analysis/v1",), ("analysis/v1", "environment/v1")):
            self.call(id=self.note(lines, aliases=aliases), source_key=source, reject=True)
        path = storage.find_record(self.root, identifier)
        path.with_name("copy.md").write_bytes(path.read_bytes())
        self.call(**correct, reject=True)
