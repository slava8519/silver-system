"""Exercise the portable environment workflow against synthetic records via Second Brain MCP."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest

from examples.analyst_vault import generate
from second_brain.mcp_server import SecondBrainMCPServer


CASES = (
    ("it", "shop-lab", "deployments", "Версия приложения по commit_sha"),
    ("personal", "trip-lab", "itinerary", "Время отправления по номеру брони"),
    ("perfumery", "scent-lab", "materials", "Состав по коду партии"),
)


class EnvironmentCardTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "Training vault"
        ids = generate(self.root)
        self.areas = ids["directions"]
        self.environments = ids["environments"]
        self.server = SecondBrainMCPServer(self.root)
        self.addCleanup(self.server.close)

    def call(self, tool: str, *, error: bool = False, server: SecondBrainMCPServer | None = None,
             **options: Any) -> dict[str, Any]:
        response = (server or self.server).call_tool(tool, options)
        self.assertEqual(response["isError"], error, response)
        data = response["content"] if error else response["structuredContent"]
        size = len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
        self.assertLessEqual(size, 4096 if tool == "record_get" else 1500, (tool, size))
        return response if error else data

    def cards(self) -> dict[str, dict[str, Any]]:
        return {key: self.call("record_get", id=identifier) for key, identifier in self.environments.items()}

    def verify_source(self, card: dict[str, Any], quote: str) -> None:
        self.assertEqual(card["body"].count(quote), 1)
        number = card["body_start"] + card["body"].splitlines().index(quote)
        result = self.call("read_lines", path=card["path"], start=number, end=number, numbered=False)
        self.assertEqual(result["text"], quote)
        citation = {"path": card["path"], "line": number, "quote": quote}
        check = self.call("vault_inspect", action="verify_citations", citations=[citation])
        self.assertTrue(check["allVerified"])

    def test_change_source_after_revision_conflict_preserves_manual_edit_and_other_environments(self) -> None:
        before = self.cards()
        for area, key, source, description in CASES:
            with self.subTest(area=area):
                original = before[key]
                identifier = original["id"]
                self.assertEqual(original["direction"], self.areas[area])
                self.assertIn("environment/v1", original["aliases"])
                line = f"- {source} — {description}."
                heading = "## Источники\n"
                body = original["body"].replace(heading, heading + line + "\n", 1)
                added = self.call("record_write", action="edit", id=identifier, revision=original["revision"], body=body)
                current = self.call("record_get", id=identifier)
                self.assertEqual(current["revision"], added["revision"])
                self.assertNotEqual(current["revision"], original["revision"])
                self.verify_source(current, line)

                # Another editor changes a different paragraph while the first client holds the old revision.
                note = "Решение владельца — сохранить обе редакции.\n"
                with closing(SecondBrainMCPServer(self.root)) as editor:
                    manual = self.call("record_write", server=editor, action="edit", id=identifier,
                                       revision=current["revision"], body=current["body"] + note)
                updated_line = f"- {source}-v2 — {description}."
                self.call("record_write", action="edit", id=identifier, revision=current["revision"],
                          body=current["body"].replace(line, updated_line), error=True)
                fresh = self.call("record_get", id=identifier)
                self.assertEqual(fresh["revision"], manual["revision"])
                self.assertEqual(fresh["body"], body + note)
                changed = self.call("record_write", action="edit", id=identifier, revision=fresh["revision"],
                                    body=fresh["body"].replace(line, updated_line))
                after = self.cards()
                selected = after[key]
                self.assertEqual(selected["revision"], changed["revision"])
                self.assertEqual(selected["body"], body.replace(line, updated_line) + note)
                self.verify_source(selected, updated_line)
                for field in ("id", "type", "direction", "path", "aliases"):
                    self.assertEqual(selected[field], original[field])
                self.assertEqual(after, {**before, key: selected})

                # Roll back only the synthetic source change. Keep the separately recorded decision.
                restored = self.call("record_write", action="edit", id=identifier, revision=selected["revision"],
                                     body=selected["body"].replace(updated_line + "\n", ""))
                before[key] = self.call("record_get", id=identifier)
                self.assertEqual(before[key]["revision"], restored["revision"])
                self.assertEqual(before[key]["body"], original["body"] + note)

    def test_create_once_preview_and_archive_a_separate_environment_in_each_area(self) -> None:
        before = self.cards()
        for area, key, source, description in CASES:
            with self.subTest(area=area):
                line = f"- {source} — {description}."
                params = dict(action="create", type="note", direction=self.areas[area],
                              request_id=f"practice/{area}/environment", title=f"Проверка {key}",
                              aliases=["environment/v1", f"extra-{area}"],
                              body=f"## Назначение\n{description}.\n\n## Границы\nУчебные данные, UTC.\n\n"
                                   f"## Источники\n{line}\n\n## Сопоставление\n{description}.\n\n"
                                   "## Связи и проверка\nПроверка подключения не проводилась.\n")
                created = self.call("record_write", **params)
                self.assertEqual(self.call("record_write", **params), created)
                identifier = created["id"]
                card = self.call("record_get", id=identifier)
                self.assertEqual(card["revision"], created["revision"])
                self.assertEqual(card["aliases"], params["aliases"])
                self.verify_source(card, line)
                listing = dict(type="note", match="environment/v1", direction=self.areas[area], limit=5)
                active = self.call("record_get", **listing)
                self.assertFalse(active["truncated"])
                self.assertEqual({row["id"] for row in active["items"]}, {identifier, self.environments[key]})
                refs = self.call("record_lifecycle", action="find_references", id=identifier)
                self.assertEqual(refs["total"], 0)
                archive = dict(action="archive", id=identifier, revision=card["revision"], force=False)
                preview = self.call("record_lifecycle", dry_run=True, **archive)
                self.assertFalse(preview["blocked"])
                self.assertEqual(self.call("record_get", id=identifier), card)
                result = self.call("record_lifecycle", dry_run=False, **archive)
                self.assertEqual(result["to"], preview["to"])
                self.assertTrue(result["to"].startswith("Archive/Notes/"))
                self.call("record_get", id=identifier, error=True)
                remaining = self.call("record_get", **listing)
                self.assertEqual([row["id"] for row in remaining["items"]], [self.environments[key]])
                self.assertEqual(self.cards(), before)
