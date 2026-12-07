"""Atomic multi-file transaction rollback, storage.create locking, and Windows LockFileEx tests."""

from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

from second_brain.core import fs_ops, state_store, storage
from second_brain.vault import api as lifecycle
from second_brain.okr import okr_editing
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Gantt, Planning
from second_brain.projects.api import ProjectMembership


class TransactionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        self.area = storage.read_record(storage.create(self.root, "direction", "ИТ-проекты"))["id"]
        self.project_path = storage.create(self.root, "project", "Запуск", direction=self.area)
        self.project = storage.read_record(self.project_path)
        self.planning = Planning(self.root)
        self.plan = self.planning.create_plan("Q4 2026")
        self.kr = KeyResults(self.root)
        self.goal = self.kr.create_objective("Релиз", plan_id=self.plan["id"], direction=self.area)

    def _fail_on(self, predicate, exc=OSError("disk interrupted")):
        real_replace = storage.replace_bytes

        def wrapped(path, before, after):
            if predicate(path):
                raise exc
            return real_replace(path, before, after)

        return patch.object(storage, "replace_bytes", side_effect=wrapped)

    def test_create_task_in_plan_rolls_back_new_task_if_plan_write_fails(self):
        plan_path = self.root / self.plan["path"]
        plan_before = plan_path.read_bytes()
        tasks_before = list((self.root / "Tasks").glob("*.md"))
        with self._fail_on(lambda p: p == plan_path):
            with self.assertRaises(OSError):
                self.planning.create_task_in_plan(
                    self.plan["id"], "Веха релиза", kind="milestone", project=self.project["id"], request_id="m-1"
                )
        self.assertEqual(list((self.root / "Tasks").glob("*.md")), tasks_before)
        self.assertEqual(plan_path.read_bytes(), plan_before)
        self.assertFalse((self.root / storage.PENDING_JOURNAL).exists())

        # Retry succeeds atomically with the same request_id.
        created = self.planning.create_task_in_plan(
            self.plan["id"], "Веха релиза", kind="milestone", project=self.project["id"], request_id="m-1"
        )
        self.assertEqual(created["kind"], "milestone")
        self.assertIn(created["id"], [item["id"] for item in self.planning.view(self.plan["id"])["items"]])
        # Idempotent replay returns the same milestone without duplicating membership.
        again = self.planning.create_task_in_plan(
            self.plan["id"], "Веха релиза", kind="milestone", project=self.project["id"], request_id="m-1"
        )
        self.assertEqual(again["id"], created["id"])
        self.assertEqual(len(self.planning.view(self.plan["id"])["items"]), 1)

    def test_okr_criteria_save_rolls_back_kr_markdown_on_state_failure(self):
        result = self.kr.create("Покрытие", objective_id=self.goal["id"], unit="%", target=90)
        kr_path = self.root / result["path"]
        added = self.kr.add_criterion(
            result["id"], title="Покрытие", kind="numeric", primary=True,
            unit="%", operator=">=", target=90, revision=result["revision"], request_id="crit-1",
        )
        kr_before = kr_path.read_bytes()
        state_path = state_store.state_path(self.root, "key_result", result["id"])
        state_before = state_path.read_bytes()
        with self._fail_on(lambda p: p == state_path):
            with self.assertRaises(OSError):
                self.kr.set_criterion_target(
                    result["id"], added["criteria"][0]["id"],
                    operator=">=", target=95, revision=added["revision"],
                )
        self.assertEqual(kr_path.read_bytes(), kr_before)
        self.assertEqual(state_path.read_bytes(), state_before)
        self.assertFalse((self.root / storage.PENDING_JOURNAL).exists())

    def test_okr_rename_and_gantt_edit_roll_back_markdown_on_state_failure(self):
        task = self.planning.create_task("Проверить релиз", direction=self.area)
        result = self.kr.create("Готовность", objective_id=self.goal["id"], task_ids=[task["id"]])
        task_path = self.root / task["path"]
        task_before = task_path.read_bytes()
        state_path = state_store.state_path(self.root, "task", task["id"])

        with self._fail_on(lambda p: p == state_path):
            with self.assertRaises(OSError):
                okr_editing.rename(
                    self.kr, task["id"], kind="task", title="Новое название",
                    revision=task["revision"], result_id=result["id"],
                )
        self.assertEqual(task_path.read_bytes(), task_before)
        self.assertFalse(state_path.exists())

        with self._fail_on(lambda p: p == state_path):
            with self.assertRaises(OSError):
                Gantt(self.root).edit({
                    "id": task["id"], "field": "brief", "actor": "manual",
                    "text": "Короткая сводка", "revision": task["revision"],
                })
        self.assertEqual(task_path.read_bytes(), task_before)
        self.assertFalse(state_path.exists())
        self.assertFalse((self.root / storage.PENDING_JOURNAL).exists())

    def test_project_membership_rolls_back_plan_markdown_on_state_failure(self):
        plan_path = self.root / self.plan["path"]
        plan_before = plan_path.read_bytes()
        state_path = state_store.state_path(self.root, "plan", self.plan["id"])
        with self._fail_on(lambda p: p == state_path):
            with self.assertRaises(OSError):
                ProjectMembership(self.root).set(
                    self.plan["id"], self.project["id"], present=True, revision=self.plan["revision"], actor="manual"
                )
        self.assertEqual(plan_path.read_bytes(), plan_before)
        self.assertFalse(state_path.exists())
        self.assertFalse((self.root / storage.PENDING_JOURNAL).exists())

    def test_lifecycle_rename_rolls_back_new_file_and_links_on_failure(self):
        note_path = storage.create(self.root, "note", "Исходная заметка", "Текст заметки.", direction=self.area)
        note = storage.read_record(note_path)
        linker_path = storage.create(
            self.root, "note", "Связанная заметка",
            f"См. [исходную]({storage.quote(note_path.name)}).", direction=self.area,
        )
        linker_before = linker_path.read_bytes()
        note_before = note_path.read_bytes()
        new_path = self.root / "Notes/Переименованная заметка.md"

        with self._fail_on(lambda p: p == linker_path):
            with self.assertRaises(OSError):
                lifecycle.rename_record(self.root, note["id"], note["revision"], "Переименованная заметка")

        self.assertTrue(note_path.is_file())
        self.assertEqual(note_path.read_bytes(), note_before)
        self.assertFalse(new_path.exists())
        self.assertEqual(linker_path.read_bytes(), linker_before)
        self.assertFalse((self.root / storage.PENDING_JOURNAL).exists())

    def test_storage_create_acquires_write_lock_and_guards_request_id(self):
        created = storage.create(self.root, "note", "Заметка А", "Текст", request_id="req-1")
        again = storage.create(self.root, "note", "Заметка А", "Текст", request_id="req-1")
        self.assertEqual(created, again)
        with self.assertRaises(storage.ConflictError):
            storage.create(self.root, "note", "Другая заметка", "Текст", request_id="req-1")

    def test_windows_lock_uses_lockfileex_shared_and_exclusive_flags(self):
        fake_kernel32 = MagicMock()
        fake_kernel32.LockFileEx.return_value = 1
        fake_kernel32.UnlockFileEx.return_value = 1
        fake_ctypes = types.SimpleNamespace(
            Structure=MagicMock,
            c_void_p=lambda v: ("void*", v),
            c_uint32=lambda v: ("u32", v),
            byref=lambda v: ("ref", v),
            windll=types.SimpleNamespace(kernel32=fake_kernel32),
            WinError=lambda: OSError("winlock failed"),
        )
        fake_msvcrt = types.SimpleNamespace(get_osfhandle=lambda fd: 4200 + fd)
        with patch.object(fs_ops, "_win_overlapped", return_value="OV"), \
                patch.dict(sys.modules, {"ctypes": fake_ctypes, "msvcrt": fake_msvcrt}):
            fs_ops._win_lock(7, write=False)
            fs_ops._win_lock(7, write=True)
            fs_ops._win_unlock(7)
        self.assertEqual(fake_kernel32.LockFileEx.call_count, 2)
        read_call, write_call = fake_kernel32.LockFileEx.call_args_list
        # Arg 1 is dwFlags: 0 for shared read, LOCKFILE_EXCLUSIVE_LOCK (2) for exclusive write.
        self.assertEqual(read_call.args[1], ("u32", 0))
        self.assertEqual(write_call.args[1], ("u32", fs_ops._WIN_LOCKFILE_EXCLUSIVE_LOCK))
        fake_kernel32.UnlockFileEx.assert_called_once()

    def test_project_brief_and_routing_roll_back_markdown_on_state_failure(self):
        import hashlib
        from second_brain.projects import api as project_updates
        from second_brain.inbox.api import Routing

        proj_before = self.project_path.read_bytes()
        state_path = state_store.state_path(self.root, "project", self.project["id"])

        with self._fail_on(lambda p: p == state_path):
            with self.assertRaises(OSError):
                project_updates.write_update(
                    self.root, self.project["id"], field="brief", text="Краткий итог.",
                    actor="manual", revision=self.project["revision"],
                )
        self.assertEqual(self.project_path.read_bytes(), proj_before)
        self.assertFalse(state_path.exists())
        self.assertFalse((self.root / storage.PENDING_JOURNAL).exists())

        rt = Routing(self.root)
        rule = rt.set_rule(self.area, "Вести статусы.", ["status"], [])
        raw = "Статус проекта готов.\n".encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()
        (self.root / "Sources/Originals" / f"{digest}.md").write_bytes(raw)
        action = {
            "kind": "project", "direction": self.area, "rule_revision": rule["revision"],
            "project": self.project["id"], "field": "status", "value": "готов",
            "quote": "Статус проекта готов.", "line": 1, "expected_revision": self.project["revision"],
        }
        with self._fail_on(lambda p: p == state_path):
            with self.assertRaises(OSError):
                rt.apply_project(action, digest)
        self.assertEqual(self.project_path.read_bytes(), proj_before)
        self.assertFalse(state_path.exists())
        self.assertFalse((self.root / storage.PENDING_JOURNAL).exists())


if __name__ == "__main__":
    unittest.main()
