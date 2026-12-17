"""Regression cases for keyed intake, visible cursors and operation-local lookup."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import patch

from second_brain.catalog.manifest import manifest
from second_brain.core import state_store, storage
from second_brain.inbox.api import Capture, inbox_activity
from second_brain.mcp_server import SecondBrainMCPServer

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class IntakeReliability(MCPServerFixture):
    def setUp(self) -> None:
        super().setUp()
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        self.call = self._call_helper(server)
        self.args = dict(action="capture_text", title="Проверка", text="Посылка готова", request_id="message/7")

    def test_key_is_scoped_to_intent_and_survives_rename_restart_archive(self) -> None:
        result = self.call("inbox_manage", self.args)
        self.assertEqual(self.call("inbox_manage", dict(self.args, compact=True)), result)
        for changes in (dict(title="Ещё"), dict(text="Другое"), dict(request_id=" "), dict(request_id="x"*129)):
            self.call("inbox_manage", {**self.args, **changes}, expect_error=True)
        other = self.call("inbox_manage", dict(self.args, request_id="message/8"))
        self.assertNotEqual(other["path"], result["path"])
        self.assertEqual(other["revision"], result["revision"])
        path = (self.root / result["path"]).rename(self.root / "Inbox/Новое имя.md")
        capture = Capture(self.root)
        self.assertEqual(capture.save_text("Посылка готова", "Проверка", request_id="message/7"), result)
        self.assertFalse((self.root / result["path"]).exists())
        self.assertEqual(len(list((self.root / "Inbox").glob("*.md"))), 2)
        window = self.call("inbox_read", dict(action="prepare_chunk", path=path.relative_to(self.root).as_posix()))
        done = self.call("inbox_manage", dict(action="apply_chunk", chunk_id=window["chunkId"],
                                              actions=[], default_context=True))
        self.assertTrue(done["fileComplete"])
        self.call("inbox_manage", dict(action="archive", apply=True))
        final = self.call("inbox_manage", self.args)
        self.assertTrue(final["alreadyProcessed"])
        self.assertEqual(final["revision"], result["revision"])
        self.assertFalse(list((self.root / "Inbox").glob("*.md")))
        self.call("inbox_manage", dict(self.args, text="Заменить"), expect_error=True)

    def test_simultaneous_captures_publish_once(self) -> None:
        def save(_: int) -> dict:
            return Capture(self.root).save_text("Контроль", request_id="ключ")
        with ThreadPoolExecutor(max_workers=5) as pool:
            receipts = list(pool.map(save, range(10)))
        self.assertTrue(all(entry == receipts[0] for entry in receipts))
        self.assertEqual(len(list((self.root / "Inbox").glob("*.md"))), 1)
        self.assertEqual(len(list(state_store.iter_state_files(self.root, "capture"))), 1)

    def test_failed_publication_rolls_back_file_arrival_and_key(self) -> None:
        replace = storage.replace_bytes

        def stop(path: Path, before: bytes | None, after: bytes) -> None:
            if path.parent.name == "arrivals":
                raise OSError("interrupted")
            replace(path, before, after)

        with patch.object(storage, "replace_bytes", stop):
            self.call("inbox_manage", self.args, expect_error=True)
        self.assertFalse(list((self.root / "Inbox").glob("*.md")))
        self.assertFalse(list((self.root / "Sources/Arrivals").glob("*.md")))
        self.assertFalse(list(state_store.iter_state_files(self.root, "capture")))
        self.assertFalse(storage.tx_journal(self.root).exists())
        self.assertEqual(self.call("inbox_manage", self.args)["path"], "Inbox/Проверка.md")

    def test_uncertain_reply_and_damaged_receipt_never_recapture(self) -> None:
        publish = storage.publish_transaction

        def lose_reply(*args: object) -> None:
            publish(*args)
            raise OSError("lost response")

        with patch.object(storage, "publish_transaction", lose_reply):
            self.call("inbox_manage", self.args, expect_error=True)
        receipt = self.call("inbox_manage", self.args)
        self.assertTrue((self.root / receipt["path"]).exists())
        (_, path), = state_store.iter_state_files(self.root, "capture")
        path.write_text("{}", encoding="utf-8")
        self.call("inbox_manage", self.args, expect_error=True)
        self.assertEqual(len(list((self.root / "Inbox").glob("*.md"))), 1)

    def test_hard_exit_cannot_present_uncommitted_intake_as_success(self) -> None:
        child = """
import os, sys
sys.path.insert(0, sys.argv[1])
from second_brain.core import storage
from second_brain.inbox.api import Capture
replace = storage.replace_bytes
def cut(path, before, after):
    replace(path, before, after)
    if path.parent.name == sys.argv[3]:
        os._exit(9)
storage.replace_bytes = cut
Capture(sys.argv[2]).save_text("Контроль", "Тест", request_id="ключ")
"""
        target = "Inbox/Тест.md"
        for gate in ("Inbox", "Arrivals", "arrivals"):
            with self.subTest(gate=gate):
                result = subprocess.run([sys.executable, "-IB", "-c", child, str(Path(__file__).resolve().parents[1]),
                                         str(self.root), gate], timeout=30)
                self.assertEqual(result.returncode, 9)
                self.assertTrue(storage.tx_journal(self.root).exists())
                self.assertNotIn(target, manifest(self.root).files)
                self.assertFalse(inbox_activity(self.root, materials=True)["items"])
                self.assertEqual(self.call("inbox_read", {"action": "list"})["total"], 0)
                for spelling in (target, "Inbox/тест.MD"):
                    self.call("inbox_read", dict(action="read", path=spelling), expect_error=True)
                    self.call("read_lines", dict(path=spelling, start=1, end=1), expect_error=True)
                self.assertTrue(storage.tx_journal(self.root).exists())
                with storage.write_lock(self.root):
                    self.assertFalse((self.root / target).exists())
                    self.assertFalse(list((self.root / "Sources/Arrivals").glob("*.md")))
                    self.assertFalse(list(state_store.iter_state_files(self.root, "capture")))
        self.assertEqual(Capture(self.root).save_text("Контроль", "Тест", request_id="ключ")["path"], target)

    def test_incomplete_chunk_needs_a_decision_or_a_new_full_window(self) -> None:
        text = ' 🪻 "флакон" \\ ' * 600 + "Ключевой факт."
        for retry in (True, False):
            item = self.call("inbox_manage", dict(action="capture_text", text=text + str(retry)))
            request = dict(action="prepare_chunk", path=item["path"])
            page = self.call("inbox_read", dict(request, max_chars=1800))
            row, = page["lines"]
            self.assertIn("nextColumn", row)
            apply = dict(action="apply_chunk", actions=[], chunk_id=page["chunkId"], default_context=True)
            for default in (True, False):
                reason = self.call("inbox_manage", dict(apply, default_context=default), expect_error=True)
                self.assertIn("nextColumn", reason)
            self.assertTrue((self.root / item["path"]).exists())
            self.assertFalse((self.root / "Sources/Processed" / (item["revision"] + ".md")).exists())
            if retry:
                session = self.root / ".second-brain/chunk_sessions" / (page["chunkId"] + ".json")
                legacy = json.loads(session.read_text())
                del legacy["partialLine"]
                session.write_text(json.dumps(legacy))
                self.assertIn("prepare_chunk", self.call("inbox_manage", apply, expect_error=True))
                full = self.call("inbox_read", dict(request, max_chars=1048576))
                self.assertEqual(full["lines"][0]["text"], text + str(retry))
                apply["chunk_id"] = full["chunkId"]
            else:
                tail = self.call("inbox_read", dict(action="read", path=item["path"], start=1,
                                                     column=row["nextColumn"], limit=1, max_chars=1048576))
                self.assertEqual(row["text"] + tail["lines"][0]["text"], text + str(retry))
                apply["actions"] = [dict(kind="context", lines=[1])]
            self.assertTrue(self.call("inbox_manage", apply)["fileComplete"])

    def test_expired_chunk_cannot_apply_aliases_without_another_prepare(self) -> None:
        item = self.call("inbox_manage", self.args)
        row = self.call("inbox_read", dict(action="prepare_chunk", path=item["path"]))
        session = self.root / ".second-brain/chunk_sessions" / (row["chunkId"] + ".json")
        os.utime(session, (1, 1))
        apply = dict(action="apply_chunk", actions=[], chunk_id=row["chunkId"], default_context=True)
        self.call("inbox_manage", apply, expect_error=True)
        self.assertTrue((self.root / item["path"]).is_file())
        fresh = self.call("inbox_read", dict(action="prepare_chunk", path=item["path"]))
        self.assertTrue(self.call("inbox_manage", dict(apply, chunk_id=fresh["chunkId"]))["fileComplete"])

    def test_budget_and_both_cursors_after_redaction_for_current_and_original(self) -> None:
        direction = storage.read_record(storage.create(self.root, "direction", "Дом"))["id"]
        text = ' 🪻 "набор" ' * 510 + "В конце."
        private = "Закрытая строка" * 150
        incoming = self.call("inbox_manage", dict(action="capture_text", text=private+"\n"+text+"\nФинал"))
        item = self.call("inbox_read", dict(action="read", path=incoming["path"], max_chars=1048576))
        self.assertEqual([x["text"] for x in item["lines"]], [private, text, "Финал"])
        self.call("inbox_manage", dict(action="process", revision=incoming["revision"], path=incoming["path"],
                  person=dict(name="Иван", new=True, key="ivan"), remaining="queue",
                  facts=[dict(kind="observation", direction=direction, visibility="personal", line=1,
                              text="Закрытая строка")]))
        request = dict(action="original", source_id=incoming["revision"])
        masked = self.call("inbox_read", dict(request, max_chars=1000, limit=1))
        self.assertTrue(masked["lines"][0]["redacted"])
        self.assertNotIn("Закрытая", str(masked))
        self.assertNotIn("nextColumn", masked["lines"][0])
        self.assertEqual(masked["nextStart"], 2)
        for remaining in (True, False):
            query = dict(request, remaining=remaining, start=2, limit=2)
            full = self.call("inbox_read", dict(query, max_chars=1048576))
            self.assertEqual([x["text"] for x in full["lines"]], [text, "Финал"])
            first = self.call("inbox_read", dict(query, max_chars=1000))
            self.assertLessEqual(len(json.dumps(first, ensure_ascii=False, separators=(",", ":")).encode()), 1000)
            self.assertEqual(first["nextStart"], 3)
            row, = first["lines"]
            tail = self.call("inbox_read", dict(query, column=row["nextColumn"], max_chars=1048576))
            self.assertEqual(row["text"] + tail["lines"][0]["text"], text)
            self.assertEqual(tail["lines"][1]["text"], "Финал")
        self.call("inbox_read", dict(request, remaining=True, start=1, column=5), expect_error=True)

    def test_index_observes_external_duplicates_replacements_moves_and_deletions(self) -> None:
        first = storage.create(self.root, "note", "Справка")
        key = storage.read_record(first)["id"]
        second = storage.create(self.root, "note", "Другая")
        other = storage.read_record(second)["id"]
        with storage.header_indexes(), patch.object(storage, "read_header", wraps=storage.read_header) as reads:
            for _ in range(5):
                self.assertEqual(storage.find_record(self.root, key), first)
            self.assertEqual(reads.call_count, 2)
            moved = first.rename(self.root / "Notes/После переименования.md")
            self.assertEqual(storage.find_record(self.root, key), moved)
            shutil.copyfile(moved, second)
            with self.assertRaises(storage.ConflictError):
                storage.find_record(self.root, key)
            with self.assertRaises(FileNotFoundError):
                storage.find_record(self.root, other)
            moved.unlink()
            self.assertEqual(storage.find_record(self.root, key), second)
        with storage.header_indexes(), patch.object(storage, "read_header", wraps=storage.read_header) as reads:
            self.assertEqual(storage.find_record(self.root, key), second)
            self.assertEqual(reads.call_count, 1)
