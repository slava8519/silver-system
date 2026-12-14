from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import originals, state_store, storage
from second_brain.inbox.api import record_arrival
from second_brain.planning.api import Cycles, Deadlines, Planning, Schedule, task_date_history
from second_brain.projects.api import close_with_cascade


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        self.planning = Planning(self.root)
        self.dates = Deadlines(self.root)
        self.task = self.planning.create_task("Проверить образцы")
        self.task_id = self.task["id"]
        self.file = self.root / self.task["path"]

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def test_completion_receipt_edit_and_manual_correction_are_independent(self) -> None:
        body = "Передача завершена 2020-03-03.\n".encode()
        digest = hashlib.sha256(body).hexdigest()
        source = f"Sources/Originals/{digest}.md"
        (self.root / source).write_bytes(body)
        received = "2020-03-06T09:00:00+05:00"
        record_arrival(self.root, "Inbox/Уведомление.md", digest, received_at=datetime.fromisoformat(received))
        close_with_cascade(self.root, target_kind="task", target_id=self.task_id, date="2020-03-03",
                           source={"path": source, "line": 1}, actor="manual", owner_confirmed=True)
        plan = self.planning.create_plan("Закрытая неделя")["id"]
        self.planning.add_task(plan, self.task_id)
        cycles = Cycles(self.root)
        cycles.close(plan, cycles.preview(plan)["revision"])
        schedule = Schedule(self.root)
        options = {"actor": "manual", "reason": "Ошибка в дате"}
        revision = schedule.preview(self.task_id, "completed", None, **options)["revision"]
        schedule.apply(self.task_id, "completed", None, revision, **options)
        changes = state_store.read_state(self.root, "task", self.task_id)["scheduleHistory"]
        changes[0]["updated"] = "2020-03-07T04:30:00Z"
        changes[1].pop("updated")  # Historical records can lack an edit timestamp.
        state_store.write_domain(self.root, "task", self.task_id, "scheduleHistory", changes)

        def history(cutoff: str) -> dict:
            return task_date_history(self.root, self.task_id, as_of=cutoff)["histories"]["completed"]

        before = self.snapshot()
        page = history("2020-03-04T23:59:59Z")
        correction, original = page["items"]
        self.assertIsNone(page["current"])
        self.assertEqual(self.planning.view(plan)["items"][0]["completed"], "2020-03-03")
        self.assertEqual((correction["before"], correction["after"], correction["revision"]), ("2020-03-03", None, revision))
        self.assertIsNone(correction["eventDate"])
        self.assertIsNone(correction["recordedAt"])
        self.assertIsNone(correction["recordedByCutoff"])
        self.assertEqual(correction["actor"], "manual")
        self.assertEqual(original["eventDate"], "2020-03-03")
        self.assertEqual(original["recordedAt"], "2020-03-07T04:30:00+00:00")
        self.assertIs(original["recordedByCutoff"], False)
        self.assertTrue(original["ownerConfirmed"])
        self.assertNotIn("ownerConfirmedAt", original)
        ref, = original["sources"]
        self.assertEqual((ref["path"], ref["line"], ref["quote"]), (source, 1, body.decode().strip()))
        self.assertEqual(ref["evidenceAt"], received)
        self.assertIs(ref["receivedByCutoff"], False)
        on_receipt = history("2020-03-06T04:00Z")["items"][1]
        self.assertTrue(on_receipt["sources"][0]["receivedByCutoff"])
        self.assertFalse(on_receipt["recordedByCutoff"])
        self.assertTrue(history("2020-03-07T04:30Z")["items"][1]["recordedByCutoff"])
        self.assertEqual(self.snapshot(), before)

        # A receipt alone cannot establish what an unavailable original said.
        (self.root / source).write_text("Другой текст.\n")
        stale = history("2020-03-08T04:30Z")["items"][1]["sources"][0]
        self.assertTrue(stale["unavailable"])
        self.assertNotIn("href", stale)
        self.assertEqual(stale["quote"], ref["quote"])
        self.assertIsNone(stale["evidenceAt"])
        self.assertIsNone(stale["receivedByCutoff"])

    def test_receipt_requires_verified_identity_path_and_offset(self) -> None:
        key = "a" * 64
        stamp = "2020-06-15T11:10:00+05:30"
        record_arrival(self.root, "Inbox/Подтверждение.md", key, received_at=datetime.fromisoformat(stamp))
        receipt = self.root / f"Sources/Arrivals/{key}.md"
        original = receipt.read_text()
        self.assertEqual(originals.arrival_time(self.root, key), datetime.fromisoformat(stamp))
        for value in (original.replace(key, "b" * 64), original.replace("Inbox/", "Notes/"),
                      original.replace("inbox_arrival", "processed_source"), original.replace("+05:30", "")):
            receipt.write_text(value)
            self.assertIsNone(originals.arrival_time(self.root, key, allow_legacy=True))
        receipt.write_text('---\nreceived_at: "' + stamp + '"\n---\n')
        self.assertIsNone(originals.arrival_time(self.root, key))
        self.assertEqual(originals.arrival_time(self.root, key, allow_legacy=True), datetime.fromisoformat(stamp))

    def test_preview_and_atomic_commit_keep_both_plans_as_references(self):
        ids = []
        for title in ("Запуск", "Неделя"):
            plan = self.planning.create_plan(title)
            ids.append(plan["id"])
            self.planning.add_task(plan["id"], self.task_id)
        before = self.snapshot()
        proposal = self.dates.preview(self.task_id, "2028-02-29")
        self.assertEqual(self.snapshot(), before)
        self.assertIsNone(proposal["before"])
        self.assertEqual({p["id"] for p in proposal["plans"]}, set(ids))
        self.assertTrue(all(self.planning.view(i)["items"][0]["due"] is None for i in ids))
        receipt = self.dates.apply(self.task_id, "2028-02-29", proposal["revision"])
        self.assertTrue(receipt["changed"])
        self.assertFalse(receipt["replayed"])
        now = self.snapshot()
        from second_brain.core import state_store
        state_rel = Path(state_store.relative_path(self.root, "task", self.task_id))
        self.assertEqual({name for name in now if now[name] != before.get(name)}, {Path(self.task["path"]), state_rel})
        for i in ids:
            item, = self.planning.view(i)["items"]
            self.assertEqual((item["id"], item["due"]), (self.task_id, "2028-02-29"))
        change, = self.dates.history(self.task_id)
        self.assertEqual(change, receipt["change"])
        self.assertEqual((change["before"], change["after"], change["line"]), (None, "2028-02-29", 0))
        self.assertNotIn("<!-- brain-due:", self.file.read_text())
        self.assertEqual(state_store.read_state(self.root, "task", self.task_id)["dueHistory"][0]["after"], "2028-02-29")

    def test_conflicts_bind_entire_task_membership_and_requested_date(self):
        proposal = self.dates.preview(self.task_id, "2027-01-06")
        with self.assertRaises(storage.ConflictError):
            self.dates.apply(self.task_id, None, proposal["revision"])
        plan = self.planning.create_plan("Календарь")
        self.planning.add_task(plan["id"], self.task_id)
        with self.assertRaises(storage.ConflictError):
            self.dates.apply(self.task_id, "2027-01-06", proposal["revision"])
        current = self.dates.preview(self.task_id, "2027-01-06")
        manual = self.file.read_bytes() + "Приоритет согласован вручную.\n".encode()
        self.file.write_bytes(manual)
        with self.assertRaises(storage.ConflictError):
            self.dates.apply(self.task_id, "2027-01-06", current["revision"])
        self.assertEqual(self.file.read_bytes(), manual)
        self.assertEqual(self.dates.history(self.task_id), [])

    def test_manual_fields_and_original_newlines_survive_and_log_stays_together(self):
        raw = self.file.read_bytes()
        custom = 'custom_fields:\n  owner: "Ольга"  # ручное поле\ndue: "2027-01-05"  # вручную\n'
        raw = raw.replace(b"---\n", b"---\n" + custom.encode(), 1).replace(b"\n", b"\r\n")
        self.file.write_bytes(raw)
        proposal = self.dates.preview(self.task_id, "2027-01-07")
        self.dates.apply(self.task_id, "2027-01-07", proposal["revision"])
        tail = "\r\n## Комментарий владельца\r\nОтдельный абзац.\r\n".encode()
        self.file.write_bytes(self.file.read_bytes() + tail)
        clear = self.dates.preview(self.task_id, None)
        self.dates.apply(self.task_id, None, clear["revision"])
        saved = self.file.read_bytes()
        self.assertTrue(saved.endswith(tail))
        self.assertNotIn(b"\n", saved.replace(b"\r\n", b""))
        self.assertIn('custom_fields:\r\n  owner: "Ольга"  # ручное поле'.encode(), saved)
        self.assertIn("# вручную".encode(), saved)
        self.assertIsNone(self.planning.task(self.task_id)["due"])
        self.assertEqual([(r["before"], r["after"]) for r in self.dates.history(self.task_id)],
                         [("2027-01-05", "2027-01-07"), ("2027-01-07", None)])
        self.assertNotIn(b"<!-- brain-due:", saved)
        self.assertNotIn("## История сроков".encode(), saved)

    def test_replay_after_a_later_change_never_restores_an_old_due(self):
        first = self.dates.preview(self.task_id, "2027-01-10")
        self.dates.apply(self.task_id, first["after"], first["revision"])
        later = self.dates.preview(self.task_id, "2027-02-02")
        self.dates.apply(self.task_id, later["after"], later["revision"])
        current = self.file.read_bytes()
        replay = self.dates.apply(self.task_id, first["after"], first["revision"])
        self.assertFalse(replay["changed"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["due"], "2027-02-02")
        self.assertEqual(replay["change"]["after"], "2027-01-10")
        self.assertEqual(self.file.read_bytes(), current)
        self.assertEqual(len(self.dates.history(self.task_id)), 2)

    def test_retry_concurrency_failed_publication_and_noop(self):
        same = self.dates.preview(self.task_id, None)
        previous = self.file.read_bytes()
        self.assertFalse(self.dates.apply(self.task_id, None, same["revision"])["changed"])
        self.assertEqual(previous, self.file.read_bytes())
        proposal = self.dates.preview(self.task_id, "2027-04-06")
        def commit():
            return self.dates.apply(self.task_id, proposal["after"], proposal["revision"])
        with patch("second_brain.core.storage.os.replace", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                commit()
        self.assertEqual(previous, self.file.read_bytes())
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: commit(), range(2)))
        self.assertEqual(sorted(r["changed"] for r in results), [False, True])
        self.assertEqual(len(self.dates.history(self.task_id)), 1)

    def test_invalid_dates_and_custom_nonscalar_due_are_preserved(self):
        for value in ("2027-02-29", "2027-2-03", "", "к пятнице"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.dates.preview(self.task_id, value)
        manual = self.file.read_bytes().replace(b"---\n", b"---\ndue: [later]\n", 1)
        self.file.write_bytes(manual)
        with self.assertRaises(ValueError):
            self.dates.preview(self.task_id, None)
        self.assertEqual(self.file.read_bytes(), manual)
