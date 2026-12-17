"""UTF-8 window fitting, review cursors and exact continuation of long Inbox lines."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain import mcp_server
from second_brain.core import storage
from second_brain.inbox import api as inbox
from second_brain.inbox.inbox_chunk_budget import fit_window_to_budget, json_bytes
from second_brain.inbox.inbox_chunk_plan import compute_window


class InboxChunkBudgetFitTests(unittest.TestCase):
    def test_sparse_prefix_includes_only_its_own_review_numbers_and_exact_cursor(self) -> None:
        rows = [f'Шаг {n} "🪻" \\' if n % 4 else "" for n in range(1, 4001)]
        remaining = [n for n in range(1, 4001) if n % 4 and n % 5]
        window = compute_window(rows, remaining, start_line=41, window_size=3960, overlap=0)
        response = {
            "file": {"window": {"start": 41, "end": 4000}, "reviewLines": window["window_review"],
                     "remainingBefore": len(remaining), "remainingAfter": 24, "nextStart": 1},
            "contextBefore": [], "lines": window["window_lines"],
        }
        # 99 and 101 bound a blank row. Previously the original review list
        # consumed the entire budget, leaving room for just one visible row.
        review = [n for n in remaining if 41 <= n <= 99]
        expected = {
            "file": {"window": {"start": 41, "end": 99}, "reviewLines": review,
                     "remainingBefore": len(remaining), "remainingAfter": len(remaining) - len(review),
                     "nextStart": 101, "budgetTruncated": True},
            "contextBefore": [], "lines": [row for row in response["lines"] if row["n"] <= 99],
        }
        self.assertTrue(fit_window_to_budget(response, window, remaining, max_chars=json_bytes(expected)))
        self.assertEqual(response, expected)
        self.assertEqual(window["win_end"], 99)
        self.assertEqual(window["window_lines"], expected["lines"])
        self.assertEqual(window["window_review"], review)
        self.assertEqual(window["remaining_after"], [n for n in remaining if n < 41 or n > 99])

    def test_long_overlap_cannot_displace_whole_review_lines(self) -> None:
        with TemporaryDirectory() as temp:
            root = storage.initialize(Path(temp))
            path = "Inbox/overlap.txt"
            rows = ["очень длинная строка " * 300, "Ранее", "Сейчас", "Затем"]
            (root / path).write_text("\n".join(rows), encoding="utf-8")
            page = inbox.prepare_chunk(root, path=path, start_line=3, overlap=2, max_chars=1800)
            self.assertLessEqual(json_bytes(page), 1800)
            self.assertEqual(page["contextBefore"], [{"n": 2, "text": "Ранее"}])
            self.assertEqual(page["file"]["reviewLines"], [3, 4])
            self.assertEqual(page["file"]["nextStart"], 1)
            self.assertEqual([row["text"] for row in page["lines"]], rows[2:])

    def test_first_row_resumes_without_losing_unicode_spaces_or_escapes(self) -> None:
        with TemporaryDirectory() as temp:
            root = storage.initialize(Path(temp))
            path = "Inbox/long.txt"
            text = '  🪻 "цветы" \t \\  ' * 200
            (root / path).write_text(text + "\n\nПродолжение", encoding="utf-8")
            page = inbox.prepare_chunk(root, path=path, max_chars=1600)
            self.assertLessEqual(json_bytes(page), 1600)
            self.assertEqual(page["file"]["window"], {"start": 1, "end": 1})
            self.assertEqual(page["file"]["nextStart"], 3)
            row, = page["lines"]
            self.assertTrue(row["lineTruncated"])
            server = mcp_server.SecondBrainMCPServer(root)
            pieces = [row["text"]]
            while "nextColumn" in row:
                self.assertTrue(row["text"])
                self.assertEqual(row["nextColumn"], 1 + sum(map(len, pieces)))
                reply = server.call_tool("inbox_read", {
                    "action": "read", "path": path, "start": row["n"],
                    "column": row["nextColumn"], "limit": 1, "max_chars": 1600,
                })
                self.assertFalse(reply.get("isError"), reply)
                row, = reply["structuredContent"]["lines"]
                pieces.append(row["text"])
            self.assertEqual("".join(pieces), text)
            applied = inbox.apply_chunk(root, chunk_id=page["chunkId"], actions=[{"kind": "context", "line": 1}])
            self.assertEqual(applied["window"], [1, 1])
            self.assertEqual(applied["nextStart"], 3)
            self.assertEqual(applied["remainingLines"], 1)

    def test_mandatory_catalog_overflow_does_not_create_a_session(self) -> None:
        with TemporaryDirectory() as temp:
            root = storage.initialize(Path(temp))
            for title in ("ИТ-проекты", "Личное", "Парфюмерия"):
                storage.create(root, "direction", title)
            (root / "Inbox" / "test.txt").write_text("Одна строка", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Увеличьте max_chars.*Сессия разбора не создана"):
                inbox.prepare_chunk(root, max_chars=1000)
            self.assertFalse(list((root / ".second-brain" / "chunk_sessions").glob("chk_*.json")))
            page = inbox.prepare_chunk(root, max_chars=8800)
            self.assertEqual(len(page["directions"]), 3)
            self.assertEqual(page["file"]["reviewLines"], [1])
