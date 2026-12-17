"""Full pagination, MCP byte limits and exact cursor resumption on a synthetic vault."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

from second_brain.core import state_store, storage, text_utils
from second_brain.interfaces.mcp import mcp_budgets
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.search import api as search, query_parser


def byte_count(payload: object) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


class SearchCompletenessTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault", language="ru")
        self.server = SecondBrainMCPServer(self.root, lang="ru")
        self.addCleanup(self.server.close)
        self.directions = [
            storage.read_record(storage.create(self.root, "direction", label))["id"]
            for label in ("ИТ-проекты", "Личное", "Парфюмерия")
        ]

    def call(self, tool: str, **kwargs: object) -> dict:
        response = self.server.call_tool(tool, kwargs)
        self.assertFalse(response["isError"], response["content"][0]["text"][:150])
        payload = response["structuredContent"]
        if "max_chars" in kwargs:
            self.assertLessEqual(byte_count(payload), kwargs["max_chars"])
        return payload

    def put(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf-8")

    def test_duplicates_before_and_after_first_500_have_one_global_order(self) -> None:
        folder = "Sources/Originals/Import/"
        for i in range(65):
            self.put(f"{folder}copy{i:03}.txt", "sandalwood test")
        self.put("Sources/Originals/000.txt", "sandalwood test")
        expected = [folder + "copy000.txt"]
        for i in range(500):
            rel = f"{folder}unique{i:03}.txt"
            self.put(rel, f"sandalwood sample number {i}")
            expected.append(rel)
        args = dict(query="sandalwood", scopes=["original"], limit=10)
        offset = 0
        actual = []
        while True:
            page = self.call("vault_search", offset=offset, **args)
            self.assertEqual(page["totalMatching"], 501)
            actual.extend(item["path"] for item in page["items"])
            if not page["truncated"]:
                break
            self.assertGreater(page["nextOffset"], offset)
            offset = page["nextOffset"]
        self.assertEqual(actual, expected)
        for i in range(70):
            self.put(f"{folder}tail{i:02}.txt", "sandalwood with many more unrelated tokens on this line")
        expected.append(folder + "tail00.txt")
        for offset in (490, 0, 501, 317, 502, 800):
            page = self.call("vault_search", offset=offset, **args)
            self.assertEqual(page["totalMatching"], len(expected))
            self.assertEqual([it["path"] for it in page["items"]], expected[offset:offset+10])
            self.assertEqual(page["truncated"], offset + page["total"] < len(expected))

    def test_history_strict_or_and_multiple_hits(self) -> None:
        records = []
        for i, direction in enumerate(self.directions):
            path = storage.create(
                self.root, "note", f"Пример {i}", "amber sand\namber red\namber green\n## История\namber blue",
                direction=direction,
            )
            record = storage.read_record(path)
            records.append((record["id"], path.relative_to(self.root).as_posix(), record["body_start"]))
        for query, mode, history, expected_lines in (
            ("amber sand OR amber blue", "any", "include", (0, 4)),
            ("amber sand OR amber blue", "all", "only", (4,)),
            ("amber sand", "any", "exclude", (0, 1)),
        ):
            with self.subTest(query=query, mode=mode, history=history):
                args = dict(query=query, history=history, match_mode=mode, hits_per_file=2, scopes=["note"])
                expected = {(rid, path, start + pos) for rid, path, start in records for pos in expected_lines}
                full = self.call("vault_search", limit=50, **args)
                self.assertEqual(full["totalMatching"], len(expected))
                self.assertEqual({(it["id"], it["path"], it["start"]) for it in full["items"]}, expected)
                for offset in (4, 0, 2):
                    page = self.call("vault_search", offset=offset, limit=2, **args)
                    self.assertEqual(page["items"], full["items"][offset:offset+2])

    def test_prefix_is_literal_and_stops_at_folder_boundary(self) -> None:
        for folder in ("IT_2026", "ITx2026", "IT-2026", "IT_2026B", "100%", "1000", "Йога"):
            self.put(f"Notes/{folder}/example.md", "sandalwood")
        for folder in ("IT_2026", "100%", "Йога"):
            prefix = unicodedata.normalize("NFD", f"Notes/{folder}")
            result = self.call("vault_search", query="sandalwood", path_prefix=prefix)
            self.assertEqual([unicodedata.normalize("NFC", x["path"]) for x in result["items"]],
                             [f"Notes/{folder}/example.md"])

    def test_explicit_snapshots_paginate_without_collapsing_copies(self) -> None:
        self.put("Reports/Example.md", "# Live note")
        for i in range(6):
            self.put(f"Sources/Originals/Import/{i} · Example.md", "---\ntype: digest\n---\nexampleword")
        self.put("Sources/Originals/Raw.txt", "exampleword")
        args = dict(query="exampleword", scopes=["original"], limit=1)
        self.assertEqual(self.call("vault_search", **args)["totalMatching"], 1)
        paths = []
        for i in range(7):
            page = self.call("vault_search", offset=i, include_snapshots=True, **args)
            self.assertEqual(page["totalMatching"], 7)
            self.assertEqual(page.get("nextOffset"), i + 1 if i < 6 else None)
            paths.extend(hit["path"] for hit in page["items"])
        self.assertEqual(len(set(paths)), 7)

    def test_read_snapshot_is_scoped_and_external_changes_refresh_the_index(self) -> None:
        key = (self.root, "direction", self.directions[0])
        path, raw = state_store.write_domain(*key, "history", ["first"])
        self.assertTrue(search.refresh_index(self.root))
        self.assertFalse(search.refresh_index(self.root))
        with patch.object(state_store, "parse_state", wraps=state_store.parse_state) as parse:
            with self.assertRaises(RuntimeError), state_store.read_snapshot():
                self.assertEqual(state_store.read_bytes(*key), raw)
                self.assertEqual(state_store.get_domain(*key, "history"), (True, ["first"]))
                self.assertEqual(state_store.get_domain(*key, "history"), (True, ["first"]))
                self.assertEqual(parse.call_count, 1)
                raise RuntimeError("interrupted projection")
        path.write_bytes(raw.replace(b"first", b"other"))
        self.assertEqual(state_store.get_domain(*key, "history"), (True, ["other"]))
        self.assertTrue(search.refresh_index(self.root))
        self.assertFalse(search.refresh_index(self.root))
        self.put("Notes/External.md", "internalmarker")
        self.assertEqual(len(search.unified_search(self.root, "internalmarker")), 1)
        self.put("Notes/External.md", "externalmarker")
        self.assertEqual(search.unified_search(self.root, "internalmarker"), [])
        self.assertEqual(len(search.unified_search(self.root, "externalmarker")), 1)

    def test_scoring_cache_respects_query_and_phrase_boundaries(self) -> None:
        parsed = query_parser.parse_query('флаконы "белый кедр" OR "светлый дуб"')
        with patch.object(query_parser, "stem_normalized_word", wraps=text_utils.stem_normalized_word) as stem:
            score = query_parser.compile_scorer(parsed)
            for _ in range(50):
                self.assertEqual(score(("Флаконами белый", "кедр")), (1, False))
                self.assertEqual(score(("Флаконами белый кедр",)), (2, True))
                self.assertEqual(score(("Светлый дуб", "Светлый дуб")), (1, True))
            self.assertEqual(stem.call_count, 5)
            self.assertEqual(query_parser.compile_scorer(parsed)(("Светлый дуб",)), (1, True))
            self.assertEqual(stem.call_count, 7)

    def test_search_budget_includes_cursor_and_unfit_first_hit_is_explicit(self) -> None:
        for i in range(12):
            self.put(f"Notes/{i}.md", 'копия "\\🙂" ' * 500)
        for budget in (1000, 1500, 4000, 8500, 40000):
            seen, offset = set(), 0
            while True:
                page = self.call("vault_search", query="копия", offset=offset, max_chars=budget, limit=12, compact=True)
                for hit in page["items"]:
                    self.assertNotIn(hit["path"], seen)
                    seen.add(hit["path"])
                if not page["truncated"]:
                    break
                self.assertGreater(page["nextOffset"], offset)
                offset = page["nextOffset"]
            self.assertEqual(len(seen), 12)
        response = self.server.call_tool("vault_search", {"query": "копия", "compact": False, "max_chars": 1000})
        self.assertTrue(response["isError"])
        with self.assertRaises(ValueError):
            mcp_budgets.compact_search_response({"items": [], "totalMatching": 2, "truncated": True}, "копия")

    def test_single_and_batch_recover_escaped_text_and_emoji(self) -> None:
        raw = ['Речь "🙂"\\\t' * 1450 + "  ,", "строка", "", "🍋" * 1000, "финиш"]
        rel = "Inbox/a.txt"
        self.put(rel, "\n".join(raw))
        for numbered in (False, True):
            expected = "\n".join(f"{n}: {s}" if numbered else s for n, s in enumerate(raw, 1))
            for budget in (1000, 1500, 4000, 9000, 40000):
                args = dict(path=rel, start=1, end=len(raw), numbered=numbered, max_chars=budget, char_offset=0)
                recovered = ""
                for _ in range(100):
                    page = self.call("read_lines", **args)
                    recovered += page["text"]
                    if not page.get("truncated"):
                        break
                    start, char = page["nextStart"], page.get("nextCharOffset", 0)
                    self.assertGreater((start, char), (args["start"], args["char_offset"]))
                    if not char:
                        recovered += "\n"
                    args.update(start=start, char_offset=char)
                self.assertEqual(recovered, expected)
        for bad in (-1, True, 999999):
            self.assertTrue(self.server.call_tool("read_lines", dict(path=rel, start=1, end=2, char_offset=bad))["isError"])

    def test_batch_advances_without_empty_fragments(self) -> None:
        items = []
        for i in range(15):
            path = f"Inbox/{i:02}.txt"
            self.put(path, ("статья 🙂" * 90 + "\n") * 40)
            items.append(dict(path=path, start=1, end=40))
        for budget in (1000, 1500, 4000, 9000, 40000):
            seen, offset = [], 0
            for _ in range(15):
                batch = self.call("read_lines", items=items, offset=offset, max_chars=budget)
                for part in batch["items"]:
                    self.assertTrue(part["text"])
                    self.assertGreater((part["nextStart"], part.get("nextCharOffset", 0)), (1, 0))
                    seen.append(part["path"])
                if "nextOffset" not in batch:
                    break
                self.assertGreater(batch["nextOffset"], offset)
                offset = batch["nextOffset"]
            self.assertEqual(seen, [it["path"] for it in items])

    def test_batch_reconstructs_all_lines_with_both_cursors(self) -> None:
        items = []
        expected = {}
        for i in range(15):
            path = f"Inbox/{i:02}.txt"
            expected[path] = f'{i} "строка"\n' + 'э🙂\t"\\' * 105 + f"\n{i} конец"
            self.put(path, expected[path])
            items.append(dict(path=path, start=1, end=3))
        recovered = dict.fromkeys(expected, "")
        for _ in range(100):
            if not items:
                break
            follow = []
            offset = 0
            while True:
                batch = self.call("read_lines", items=items, offset=offset, numbered=False, max_chars=1000)
                for part in batch["items"]:
                    path = part["path"]
                    recovered[path] += part["text"]
                    if "nextStart" in part:
                        char = part.get("nextCharOffset", 0)
                        if char == 0:
                            recovered[path] += "\n"
                        follow.append(dict(path=path, start=part["nextStart"], end=3, char_offset=char))
                if "nextOffset" not in batch:
                    break
                self.assertGreater(batch["nextOffset"], offset)
                offset = batch["nextOffset"]
            items = follow
        self.assertFalse(items)
        self.assertEqual(recovered, expected)

    def test_batch_oversized_error_is_reported_without_repeating_cursor(self) -> None:
        items = [dict(path="Notes/" + ("x/" * 600) + "missing.md", start=1, end=2)]
        result = self.server.call_tool("read_lines", {"items": items, "max_chars": 1000})
        self.assertTrue(result["isError"])
