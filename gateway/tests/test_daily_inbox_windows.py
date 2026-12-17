"""A daily Inbox review can change the requested window without losing its place."""
from __future__ import annotations

from daily_harness import DailyHarness
from second_brain_gateway.policy import compact


class DailyInboxWindows(DailyHarness):
    async def test_growing_windows_keep_source_and_cursor(self) -> None:
        detail = ("Проверили расписание подготовки стенда. Уточнили состав рабочей группы, "
                  "последовательность действий и ожидаемый итог.")
        rows = [{"n": n, "text": f"Пункт {n}. {detail}"} for n in range(1, 284)]
        captured = await self.call("inbox_manage", action="capture_text", title="Протокол",
                                   text="\n".join(row["text"] for row in rows))
        page = await self.call("inbox_read", action="read", path=captured["path"], limit=100, max_chars=30_000)
        self.assertEqual(page["lines"], rows[:100])

        # Omit start_line throughout. Each committed window determines the next start.
        windows = (
            ("inbox_read", 1, 40, 40, 30_000),
            ("inbox_read", 41, 120, 80, 30_000),
            ("inbox_manage", 121, 283, 500, 1024 * 1024),
        )
        for tool, start, end, size, budget in windows:
            window = await self.call(tool, action="prepare_chunk", path=captured["path"],
                                     window_size=size, overlap=5, include_catalog="auto", max_chars=budget)
            next_start = end + 1 if end < len(rows) else None
            self.assertEqual(window["file"]["reviewLines"], list(range(start, end + 1)))
            self.assertEqual(window["file"]["nextStart"], next_start)
            self.assertEqual(window["lines"], rows[start - 1:end])
            self.assertEqual(window["contextBefore"], rows[max(0, start - 6):start - 1])
            delivered = len(compact(window).encode("utf-8"))
            self.assertLessEqual(delivered, budget)
            if next_start is None:
                self.assertGreater(delivered, 40_000)

            receipt = await self.call("inbox_manage", action="apply_chunk", chunk_id=window["chunkId"],
                                      actions=[], default_context=True)
            self.assertEqual(receipt["source"]["id"], captured["revision"])
            self.assertEqual(receipt["window"], [start, end])
            self.assertEqual(receipt["contextCount"], end - start + 1)
            self.assertEqual(receipt["remainingLines"], len(rows) - end)
            self.assertEqual(receipt["nextStart"], next_start)
            self.assertEqual(receipt["fileComplete"], next_start is None)

        self.assertEqual(receipt["check"]["status"], "ok")
        self.assertNotIn("archiveIssue", receipt)
        for tool in ("inbox_read", "inbox_manage"):
            original = await self.call(tool, action="original", source_id=captured["revision"],
                                       limit=len(rows), max_chars=1024 * 1024)
            self.assertEqual(original["lines"], rows)
            await self.error(tool, action="list", limit=len(rows))
