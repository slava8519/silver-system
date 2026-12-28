import errno
import hashlib
from pathlib import Path
from unittest.mock import patch
from second_brain.core import state_store, storage
from second_brain.vault import api as lifecycle
from second_brain.vault import api as vault_check
from second_brain.okr.api import KeyResults
from second_brain.people.api import Teams
from second_brain.planning.api import Cycles, Dependencies, Planning
from second_brain.projects import api as projects
from second_brain.projects.api import ProjectMembership

if __package__:
    from .lifecycle_fixture import LifecycleFixture
else:
    from lifecycle_fixture import LifecycleFixture


class LifecycleTests(LifecycleFixture):
    def test_self_cited_card_rename_preserves_attribution_and_returns_the_committed_revision(self) -> None:
        for kind, title in (("project", "Стенд"), ("direction", "Дом"), ("direction", "Парфюмерия")):
            with self.subTest(title=title):
                quote = "Проверка пройдена 22 ноября."
                path = storage.create(self.root, kind, title, quote)
                record = storage.read_record(path)
                ref = {"path": path.relative_to(self.root).as_posix(), "line": record["body_start"], "quote": quote}
                before = projects.write_update(self.root, record["id"], field="brief", text="Проверка пройдена.",
                                               sources=[ref], revision=record["revision"])
                args = (self.root, record["id"], before["revision"], title + " 2")
                preview = lifecycle.rename_record(*args, dry_run=True)
                self.assertEqual(projects.read_updates(self.root, record["id"]), before)
                renamed = lifecycle.rename_record(*args)
                current = projects.read_updates(self.root, record["id"])
                self.assertEqual(current["brief"]["author"], before["brief"]["author"])
                self.assertFalse(current["brief"]["manual"])
                self.assertEqual(current["brief"]["entryId"], before["brief"]["entryId"])
                source, = current["brief"]["sources"]
                self.assertEqual((source["path"], source["quote"], source["available"]), (renamed["to"], quote, True))
                self.assertEqual(preview["revision"], current["revision"])
                self.assertEqual(renamed["revision"], current["revision"])
                lifecycle.rename_record(self.root, record["id"], renamed["revision"], title + " 3")

    def test_os_link_fallback_on_cloud_errnos_preserves_exclusivity(self):
        # ENOTSUP and EOPNOTSUPP share a value on Linux. Each case needs a fresh vault.
        for name in ("EPERM", "ENOTSUP", "EOPNOTSUPP", "EXDEV", "EMLINK"):
            code = getattr(errno, name)
            with self.subTest(name=name, errno=code):
                sub = Path(self.temp.name) / f"fs_{name}"
                err = OSError(code, "hard links unsupported")
                with patch.object(storage.os, "link", side_effect=err):
                    storage.initialize(sub)
                    home_before = (sub / "Home.md").read_bytes()
                    (sub / "Home.md").write_bytes(b"custom home\n")
                    storage.initialize(sub)
                    self.assertEqual((sub / "Home.md").read_bytes(), b"custom home\n")
                    self.assertNotEqual(home_before, b"custom home\n")

                    first = storage.create(sub, "note", "Duplicate Name", "first body")
                    second = storage.create(sub, "note", "Duplicate Name", "second body")
                    self.assertNotEqual(first, second)
                    self.assertEqual(storage.read_record(first)["body"], "first body")
                    self.assertEqual(storage.read_record(second)["body"], "second body")

                    with self.assertRaises(storage.ConflictError):
                        storage.replace_bytes(first, None, b"overwrite attempt")
                    self.assertEqual(storage.read_record(first)["body"], "first body")

        with patch.object(storage.os, "link", side_effect=OSError(errno.EACCES, "denied")):
            with self.assertRaises(OSError) as ctx:
                storage.create(self.root, "note", "Denied Note")
            self.assertEqual(ctx.exception.errno, errno.EACCES)

    def test_find_references_detects_all_managed_and_link_references(self):
        dir_path = storage.create(self.root, "direction", "ИТ-проекты", "Описание")
        dir_rec = storage.read_record(dir_path)
        proj_path = storage.create(self.root, "project", "Запуск", direction=dir_rec["id"])
        proj_rec = storage.read_record(proj_path)
        note_path = storage.create(
            self.root,
            "note",
            "Протокол",
            f"См. [Направление]({storage.os.path.relpath(dir_path, self.root / 'Notes').replace(storage.os.sep, '/')})",
            direction=dir_rec["id"],
        )
        note_rec = storage.read_record(note_path)

        planning = Planning(self.root)
        task1 = planning.create_task("Задача А", project=proj_rec["id"])
        task2 = planning.create_task("Задача Б", direction=dir_rec["id"])
        Dependencies(self.root).link(task2["id"], task1["id"], actor="manual")

        plan = planning.create_plan("План Q4")
        planning.add_task(plan["id"], task1["id"])
        ProjectMembership(self.root).set(plan["id"], proj_rec["id"], present=True, revision=planning.view(plan["id"])["revision"])

        okr = KeyResults(self.root)
        obj = okr.create_objective("Цель 1", plan_id=plan["id"], direction=dir_rec["id"])
        kr = okr.create("КР 1", objective_id=obj["id"], task_ids=[task2["id"]])
        okr.context_project(kr["id"], proj_rec["id"], present=True, revision=kr["revision"])

        # Add a Markdown link to note_path inside an unmanaged note and a code block false positive.
        (self.root / "Notes" / "Index.md").write_text(
            f"# Оглавление\n\n[Протокол]({note_path.name}#top)\n\n```\n[Код]({note_path.name})\n```\n",
            encoding="utf-8",
        )
        # Add inline code false positive inside another note.
        storage.create(self.root, "note", "Памятка", f"Пример: `[{note_rec['title']}]({note_path.name})`")

        dir_refs = lifecycle.find_references(self.root, dir_rec["id"])
        dir_ref_paths = {r["path"] for r in dir_refs}
        self.assertEqual(
            dir_ref_paths,
            {
                proj_path.relative_to(self.root).as_posix(),
                note_path.relative_to(self.root).as_posix(),
                task2["path"],
                obj["path"],
                kr["path"],
            },
        )
        self.assertIn("YAML direction", next(r["reason"] for r in dir_refs if r["path"] == proj_path.relative_to(self.root).as_posix()))

        proj_refs = lifecycle.find_references(self.root, proj_rec["id"])
        self.assertEqual({r["path"] for r in proj_refs}, {task1["path"], plan["path"], kr["path"]})

        task1_refs = lifecycle.find_references(self.root, task1["id"])
        self.assertEqual({r["path"] for r in task1_refs}, {plan["path"], task2["path"]})

        note_refs = lifecycle.find_references(self.root, note_rec["id"])
        self.assertEqual(len(note_refs), 1)
        self.assertEqual(note_refs[0]["path"], "Notes/Index.md")
        self.assertEqual(note_refs[0]["type"], "markdown")

        # Also test person/team references including Settings/Owner.md and custom member marker.
        teams = Teams(self.root)
        p1 = teams.create_person("Анна Смирнова", request_id="p1")
        group = teams.create("Команда", request_id="g1")
        group = teams.member(group["id"], p1["id"], present=True, revision=group["revision"])
        teams.set_context(revision=teams.context()["revision"], owner=p1["id"], team=group["id"])
        p1_refs = lifecycle.find_references(self.root, p1["id"])
        self.assertEqual({r["path"] for r in p1_refs}, {group["path"], "Settings/Owner.md"})
        owner_ref = next(r for r in p1_refs if r["path"] == "Settings/Owner.md")
        self.assertEqual(owner_ref["type"], "owner_profile")
        self.assertIn("owner", owner_ref["reason"])

    def test_archive_record_dry_run_blocking_force_links_and_collisions(self):
        dir_path = storage.create(self.root, "direction", "Личное")
        dir_id = storage.read_record(dir_path)["id"]
        other_path = storage.create(self.root, "note", "Связанная заметка", direction=dir_id)
        note_path = storage.create(
            self.root,
            "note",
            "Черновик",
            f"Смотри [соседку]({other_path.name}#sec) и [себя](Черновик.md#self) и [внешний](https://example.com).\n\n```\n[код]({other_path.name})\n```\n",
            direction=dir_id,
        )
        note_rec = storage.read_record(note_path)

        # Create an incoming link to note_path from a second note.
        linker_path = storage.create(self.root, "note", "Ссылка", f"См. [Черновик]({note_path.name})")
        linker_rec = storage.read_record(linker_path)

        # Stale revision fails with ConflictError.
        with self.assertRaises(storage.ConflictError):
            lifecycle.archive_record(self.root, note_rec["id"], "0" * 64)

        # Dry run when blocked reports references and blocked=True without modifying files.
        preview_blocked = lifecycle.archive_record(self.root, note_rec["id"], note_rec["revision"], dry_run=True)
        self.assertTrue(preview_blocked["dryRun"])
        self.assertTrue(preview_blocked["blocked"])
        self.assertEqual(preview_blocked["from"], "Notes/Черновик.md")
        self.assertEqual(preview_blocked["to"], "Archive/Notes/Черновик.md")
        self.assertEqual(len(preview_blocked["references"]), 1)
        self.assertTrue(note_path.exists())
        self.assertFalse((self.root / "Archive/Notes/Черновик.md").exists())

        # Dry run with force=True reports blocked=False.
        preview_forced = lifecycle.archive_record(self.root, note_rec["id"], note_rec["revision"], force=True, dry_run=True)
        self.assertFalse(preview_forced["blocked"])

        # Non-forced archive fails with ConflictError mentioning reference count.
        with self.assertRaises(storage.ConflictError) as ctx:
            lifecycle.archive_record(self.root, note_rec["id"], note_rec["revision"])
        self.assertIn("1", str(ctx.exception))
        self.assertTrue(note_path.exists())

        # Delete the incoming reference cleanly first, then archive without force.
        lifecycle.delete_record(self.root, linker_rec["id"], linker_rec["revision"])
        self.assertFalse(linker_path.exists())

        with patch.object(storage.os, "link", side_effect=OSError(errno.ENOTSUP, "no hardlink")):
            archived = lifecycle.archive_record(self.root, note_rec["id"], note_rec["revision"])
        self.assertEqual(archived["action"], "archive")
        self.assertFalse(archived["dryRun"])
        self.assertEqual(archived["to"], "Archive/Notes/Черновик.md")
        self.assertFalse(note_path.exists())
        archived_file = self.root / archived["to"]
        self.assertTrue(archived_file.is_file())
        archived_text = archived_file.read_text(encoding="utf-8")
        self.assertIn(f"[соседку](../../Notes/{storage.quote(other_path.name)}#sec)", archived_text)
        self.assertIn("[себя](%D0%A7%D0%B5%D1%80%D0%BD%D0%BE%D0%B2%D0%B8%D0%BA.md#self)", archived_text)
        self.assertIn("[внешний](https://example.com)", archived_text)
        self.assertIn(f"[код]({other_path.name})", archived_text)

        # Collision handling: create another note with the same filename and archive it too.
        second_path = storage.create(self.root, "note", "Черновик", "Вторая версия")
        second_rec = storage.read_record(second_path)
        archived2 = lifecycle.archive_record(self.root, second_rec["id"], second_rec["revision"])
        self.assertEqual(archived2["to"], "Archive/Notes/Черновик (2).md")
        self.assertTrue((self.root / "Archive/Notes/Черновик (2).md").is_file())
        self.assertEqual(storage.read_record(archived_file)["id"], note_rec["id"])

        # Unsupported type (team) raises ValueError.
        team = Teams(self.root).create("Команда", request_id="unsupported-team")
        with self.assertRaises(ValueError):
            lifecycle.archive_record(self.root, team["id"], team["revision"])

        # Clean draft plan archives cleanly; active plan with content and closed plan are protected.
        planning = Planning(self.root)
        draft_plan = planning.create_plan("Черновой план", status="draft")
        archived_plan = lifecycle.archive_record(self.root, draft_plan["id"], draft_plan["revision"])
        self.assertEqual(archived_plan["action"], "archive")
        self.assertEqual(archived_plan["to"], "Archive/Plans/Черновой план.md")
        self.assertFalse((self.root / draft_plan["path"]).exists())
        self.assertTrue((self.root / archived_plan["to"]).is_file())

        active_plan = planning.create_plan("Активный план")
        task = planning.create_task_in_plan(active_plan["id"], "Обычная задача")
        with self.assertRaises(storage.ConflictError):
            lifecycle.archive_record(self.root, active_plan["id"], planning.view(active_plan["id"])["revision"])
        Cycles(self.root).close(active_plan["id"], Cycles(self.root).preview(active_plan["id"])["revision"])
        with self.assertRaises(storage.ConflictError):
            lifecycle.archive_record(self.root, active_plan["id"], planning.view(active_plan["id"])["revision"])
        self.assertTrue((self.root / task["path"]).exists())

    def test_delete_record_preview_blocking_force_and_conflict(self):
        dir_path = storage.create(self.root, "direction", "Парфюмерия")
        dir_rec = storage.read_record(dir_path)
        task = Planning(self.root).create_task("Собрать формулу", direction=dir_rec["id"])

        # Preview deletion of referenced direction.
        preview = lifecycle.delete_record(self.root, dir_rec["id"], dir_rec["revision"], dry_run=True)
        self.assertTrue(preview["blocked"])
        self.assertEqual(preview["path"], "Directions/Парфюмерия.md")
        self.assertEqual(len(preview["references"]), 1)
        self.assertTrue(dir_path.exists())

        with self.assertRaises(storage.ConflictError):
            lifecycle.delete_record(self.root, dir_rec["id"], "stale-rev")

        with self.assertRaises(storage.ConflictError) as ctx:
            lifecycle.delete_record(self.root, dir_rec["id"], dir_rec["revision"])
        self.assertIn("1", str(ctx.exception))
        self.assertTrue(dir_path.exists())

        forced = lifecycle.delete_record(self.root, dir_rec["id"], dir_rec["revision"], force=True)
        self.assertFalse(forced["dryRun"])
        self.assertFalse(dir_path.exists())
        self.assertTrue((self.root / task["path"]).exists())

    def test_rename_record_rewrites_links_handles_collisions_case_and_sealed_blocks(self):
        dir_path = storage.create(self.root, "direction", "ИТ")
        dir_id = storage.read_record(dir_path)["id"]
        note_path = storage.create(self.root, "note", "Старое имя", "Текст #tag\n", direction=dir_id)
        note_rec = storage.read_record(note_path)
        proj_path = storage.create(
            self.root,
            "project",
            "Проект Альфа",
            f"Ссылка на [заметку](../Notes/{storage.quote(note_path.name)}#sec \"Подсказка\").\n",
            direction=dir_id,
        )
        proj_rec = storage.read_record(proj_path)

        planning = Planning(self.root)
        task1 = planning.create_task("Старая задача", project=proj_rec["id"])
        task2 = planning.create_task("Зависимая задача", direction=dir_id)
        Dependencies(self.root).link(task2["id"], task1["id"], actor="manual")
        plan = planning.create_plan("План 2026")
        planning.add_task(plan["id"], task1["id"])
        ProjectMembership(self.root).set(plan["id"], proj_rec["id"], present=True, revision=planning.view(plan["id"])["revision"])

        # Also add an inline code snippet and fenced block in another note that must stay untouched.
        guard_note = storage.create(
            self.root,
            "note",
            "Памятка",
            f"Живая: [см]({storage.quote(note_path.name)}) и код `[{note_rec['title']}]({storage.quote(note_path.name)})`.\n\n```\n[блок]({storage.quote(note_path.name)})\n```\n",
        )

        # Dry run preview does not mutate disk.
        preview = lifecycle.rename_record(self.root, note_rec["id"], note_rec["revision"], "Новое имя", dry_run=True)
        self.assertTrue(preview["dryRun"])
        self.assertEqual(preview["from"], "Notes/Старое имя.md")
        self.assertEqual(preview["to"], "Notes/Новое имя.md")
        self.assertEqual(set(preview["updatedLinks"]), {proj_path.relative_to(self.root).as_posix(), guard_note.relative_to(self.root).as_posix()})
        self.assertTrue(note_path.exists())
        self.assertFalse((self.root / "Notes/Новое имя.md").exists())

        # Execute rename under ENOTSUP fallback too.
        with patch.object(storage.os, "link", side_effect=OSError(errno.ENOTSUP, "no hardlink")):
            renamed = lifecycle.rename_record(self.root, note_rec["id"], note_rec["revision"], "Новое имя")
        new_note_path = self.root / renamed["to"]
        self.assertFalse(note_path.exists())
        self.assertTrue(new_note_path.is_file())
        self.assertEqual(renamed["revision"], hashlib.sha256(new_note_path.read_bytes()).hexdigest())
        self.assertEqual(storage.read_record(new_note_path)["title"], "Новое имя")
        self.assertEqual(
            proj_path.read_text(encoding="utf-8").splitlines()[-1],
            'Ссылка на [заметку](../Notes/%D0%9D%D0%BE%D0%B2%D0%BE%D0%B5%20%D0%B8%D0%BC%D1%8F.md#sec "Подсказка").',
        )
        guard_text = guard_note.read_text(encoding="utf-8")
        self.assertIn("[см](%D0%9D%D0%BE%D0%B2%D0%BE%D0%B5%20%D0%B8%D0%BC%D1%8F.md)", guard_text)
        self.assertIn(f"`[{note_rec['title']}]({storage.quote(note_path.name)})`", guard_text)
        self.assertIn(f"[блок]({storage.quote(note_path.name)})", guard_text)

        # Rename task1 and verify Plans/ and Tasks/ links update while vault_check stays ok.
        t1_renamed = lifecycle.rename_record(self.root, task1["id"], task1["revision"], "Новая задача")
        self.assertEqual(t1_renamed["to"], "Tasks/Новая задача.md")
        from second_brain.core import state_store
        self.assertEqual(
            set(t1_renamed["updatedLinks"]),
            {
                plan["path"],
                task2["path"],
                state_store.relative_path(self.root, "plan", plan["id"]),
                state_store.relative_path(self.root, "task", task2["id"]),
            },
        )
        self.assertIn("../Tasks/%D0%9D%D0%BE%D0%B2%D0%B0%D1%8F%20%D0%B7%D0%B0%D0%B4%D0%B0%D1%87%D0%B0.md", (self.root / plan["path"]).read_text(encoding="utf-8"))
        self.assertEqual(vault_check.check_vault(self.root)["status"], "ok")

        # Close the plan, then rename proj_path and verify sealed brain-cycle snapshot is NOT broken!
        close_preview = Cycles(self.root).preview(plan["id"])
        Cycles(self.root).close(plan["id"], close_preview["revision"])
        proj_rec_latest = storage.read_record(proj_path)
        proj_renamed = lifecycle.rename_record(self.root, proj_rec_latest["id"], proj_rec_latest["revision"], "Проект Бета")
        self.assertEqual(proj_renamed["to"], "Projects/Проект Бета.md")
        check = vault_check.check_vault(self.root)
        self.assertEqual(check["status"], "ok", check)

        # Collision avoidance: renaming note to "Памятка" (which already exists) uses ID suffix.
        new_note_rec = storage.read_record(new_note_path)
        collided = lifecycle.rename_record(self.root, new_note_rec["id"], new_note_rec["revision"], "Памятка")
        self.assertEqual(collided["to"], f"Notes/Памятка ({new_note_rec['id']}).md")
        self.assertTrue((self.root / collided["to"]).is_file())
        self.assertTrue(guard_note.is_file())

        # Case-only rename on macOS case-insensitive APFS changes actual filename casing.
        ascii_path = storage.create(self.root, "note", "AlphaNote", "body")
        ascii_rec = storage.read_record(ascii_path)
        storage.create(self.root, "note", "RefToAlpha", "[Alpha](AlphaNote.md)")
        case_res = lifecycle.rename_record(self.root, ascii_rec["id"], ascii_rec["revision"], "alphanote")
        self.assertEqual(case_res["to"], "Notes/alphanote.md")
        self.assertIn("alphanote.md", [p.name for p in (self.root / "Notes").iterdir()])
        self.assertIn("[Alpha](alphanote.md)", (self.root / "Notes/RefToAlpha.md").read_text(encoding="utf-8"))
