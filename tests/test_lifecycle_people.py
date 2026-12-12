from codecs import BOM_UTF8
from pathlib import Path
from examples.inbox_vault import generate as generate_inbox_vault
from second_brain.core import state_store, storage
from second_brain.vault import api as lifecycle
from second_brain.vault import api as vault_check
from second_brain.inbox.api import Batch, Inbox, Routing
from second_brain.okr.api import KeyResults
from second_brain.people import people
from second_brain.people.api import People, Teams
from second_brain.planning.api import Planning, set_parent

if __package__:
    from .lifecycle_fixture import LifecycleFixture
else:
    from lifecycle_fixture import LifecycleFixture


class LifecyclePeopleTests(LifecycleFixture):
    def test_merge_people_combines_aliases_recomputes_facts_versions_groups_owner_and_receipts(self):
        dir_it = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        dir_life = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]
        inbox = Inbox(self.root)
        svc = People(self.root)
        teams = Teams(self.root)

        # Source 1: shared fact imported to BOTH keep and merge (duplicate fact) + unique shared fact on keep.
        (self.root / "Inbox" / "s1.txt").write_text(
            "Лидия ведёт релиз\nЛидия готовит стенд\n",
            encoding="utf-8",
        )
        rev1 = inbox.preview("Inbox/s1.txt")["revision"]
        r1 = inbox.process({
            "path": "Inbox/s1.txt",
            "revision": rev1,
            "person": {"name": "Лидия Белова", "aliases": ["Лида"], "new": True},
            "facts": [
                {"kind": "role", "direction": dir_it, "visibility": "shared", "line": 1, "text": "Лидия ведёт релиз"},
                {"kind": "fact", "direction": dir_it, "visibility": "shared", "line": 2, "text": "Лидия готовит стенд"},
            ],
        })
        keep_id = r1["personId"]

        # Source 2: creates duplicate card "Лидия Б." with duplicate fact from s1 AND a unique personal fact + unique shared fact.
        (self.root / "Inbox" / "s2.txt").write_text(
            "Лидия ведёт релиз\nЛюбит утренние обзоры\nОтвечает за дежурство\n",
            encoding="utf-8",
        )
        rev2 = inbox.preview("Inbox/s2.txt")["revision"]
        r2 = inbox.process({
            "path": "Inbox/s2.txt",
            "revision": rev2,
            "person": {"name": "Лидия Б.", "aliases": ["Лида", "Б. Лидия"], "new": True},
            "facts": [
                {"kind": "observation", "direction": dir_life, "visibility": "personal", "line": 2, "text": "Любит утренние обзоры"},
                {"kind": "role", "direction": dir_it, "visibility": "shared", "line": 3, "text": "Отвечает за дежурство"},
            ],
        })
        merge_id = r2["personId"]

        # Also add exact duplicate of s1 line 1 onto merge card directly via People.apply, and correct the shared fact on merge.
        merge_detail = svc.detail(merge_id, personal=True)
        with storage.write_lock(self.root):
            svc.apply(
                {"id": merge_id},
                {"id": r1["source"]["id"], "path": r1["source"]["path"]},
                [{"kind": "role", "direction": dir_it, "visibility": "shared", "line": 1, "text": "Лидия ведёт релиз"}],
            )
        merge_detail = svc.detail(merge_id, personal=True)
        duty_fact = next(f for f in merge_detail["facts"] if f["text"] == "Отвечает за дежурство")
        merge_detail = svc.correct({
            "id": merge_id,
            "factId": duty_fact["id"],
            "revision": merge_detail["revision"],
            "text": "Координирует дежурства",
        })

        # Also create a batch-processed receipt referencing merge_id.
        rule = Routing(self.root).set_rule(dir_it, "Сохраняй общие факты о людях.", [], ["shared"])
        (self.root / "Inbox" / "s3.txt").write_text("Лидия Б. помогает команде\n", encoding="utf-8")
        batch = Batch(self.root)
        preview_b = inbox.preview("Inbox/s3.txt")
        batch_res = batch.apply({
            "path": "Inbox/s3.txt",
            "revision": preview_b["revision"],
            "actions": [{
                "kind": "person",
                "line": 1,
                "quote": "Лидия Б. помогает команде",
                "direction": dir_it,
                "fact_kind": "fact",
                "visibility": "shared",
                "rule_revision": rule["revision"],
                "person": {"id": merge_id},
            }],
        })
        self.assertEqual(len(batch_res["applied"]), 1)
        self.assertEqual(batch_res["check"]["status"], "ok")

        # Put merge_id in two teams (one overlapping with keep_id, one exclusive to merge_id) and set Owner.md to merge_id.
        g_overlap = teams.create("Релизная группа", request_id="g-overlap")
        g_overlap = teams.member(g_overlap["id"], keep_id, present=True, revision=g_overlap["revision"])
        g_overlap = teams.member(g_overlap["id"], merge_id, present=True, revision=g_overlap["revision"])
        g_only_merge = teams.create("Дежурные", request_id="g-merge")
        g_only_merge = teams.member(g_only_merge["id"], merge_id, present=True, revision=g_only_merge["revision"])
        teams.set_context(revision=teams.context()["revision"], owner=merge_id, team=g_only_merge["id"])

        keep_rev = svc.detail(keep_id)["revision"]
        merge_rev = svc.detail(merge_id)["revision"]

        # Validation & conflict checks.
        with self.assertRaises(ValueError):
            lifecycle.merge_people(self.root, keep_id, keep_id, keep_rev, keep_rev)
        with self.assertRaises(storage.ConflictError):
            lifecycle.merge_people(self.root, keep_id, merge_id, "wrong", merge_rev)
        with self.assertRaises(storage.ConflictError):
            lifecycle.merge_people(self.root, keep_id, merge_id, keep_rev, "wrong")

        # Dry run makes no disk changes.
        preview = lifecycle.merge_people(self.root, keep_id, merge_id, keep_rev, merge_rev, dry_run=True)
        self.assertTrue(preview["dryRun"])
        self.assertEqual(preview["transferredFacts"], 3)
        self.assertEqual(preview["skippedFacts"], 1)
        self.assertTrue(preview["updatedOwner"])
        self.assertEqual(len(preview["updatedGroups"]), 2)
        self.assertTrue((self.root / svc.detail(merge_id)["path"]).is_file())

        # Execute merge.
        merged = lifecycle.merge_people(self.root, keep_id, merge_id, keep_rev, merge_rev)
        self.assertFalse(merged["dryRun"])
        self.assertEqual(merged["aliases"], ["Лида", "Лидия Б.", "Б. Лидия"])
        self.assertEqual(merged["transferredFacts"], 3)
        self.assertEqual(merged["skippedFacts"], 1)
        self.assertTrue(merged["updatedOwner"])
        self.assertTrue((self.root / merged["archivedTo"]).is_file())
        with self.assertRaises(FileNotFoundError):
            svc.detail(merge_id)

        # Public detail never leaks personal observation; personal detail includes all 5 unique facts + preserved version history!
        public = svc.detail(keep_id, personal=False)
        private = svc.detail(keep_id, personal=True)
        self.assertEqual(len(public["facts"]), 4)
        self.assertEqual(len(private["facts"]), 5)
        self.assertNotIn("Любит утренние обзоры", str(public))
        transferred_duty = next(f for f in public["facts"] if f["text"] == "Координирует дежурства")
        self.assertEqual(transferred_duty["id"], people.fact_id(keep_id, transferred_duty["sourceId"], transferred_duty))
        self.assertFalse(transferred_duty["editedInFile"])
        self.assertEqual(transferred_duty["history"], [{"action": "imported", "text": "Отвечает за дежурство"}])

        # Groups and Owner.md now point cleanly to keep_id without duplicates.
        self.assertEqual([m["id"] for m in teams.show(g_overlap["id"])["members"]], [keep_id])
        self.assertEqual([m["id"] for m in teams.show(g_only_merge["id"])["members"]], [keep_id])
        self.assertEqual(teams.context()["owner"]["id"], keep_id)

        # Full vault integrity check passes 100%!
        check = vault_check.check_vault(self.root)
        self.assertEqual(check["status"], "ok", check)

    def test_merge_people_on_synthetic_inbox_vault_keeps_vault_check_clean(self):
        demo_root = Path(self.temp.name) / "practice_vault"
        generate_inbox_vault(demo_root, with_teams=True)
        svc = People(demo_root)
        lydia = svc.candidates("Лидия Белова")[0]
        eva = svc.candidates("Ева Ланская")[0]
        lydia_rev = svc.detail(lydia["id"])["revision"]
        eva_rev = svc.detail(eva["id"])["revision"]

        res = lifecycle.merge_people(demo_root, lydia["id"], eva["id"], lydia_rev, eva_rev)
        self.assertTrue((demo_root / res["archivedTo"]).is_file())
        check = vault_check.check_vault(demo_root)
        self.assertEqual(check["status"], "ok", check)
        self.assertEqual(len(svc.detail(lydia["id"], personal=True)["facts"]), 4)

    def test_merge_people_into_legacy_keep_preserves_all_facts_and_vault_check(self):
        demo_root = Path(self.temp.name) / "legacy_keep_vault"
        generate_inbox_vault(demo_root, with_teams=True)
        svc = People(demo_root)
        lydia = svc.detail(svc.candidates("Лидия Белова")[0]["id"], personal=True)
        eva = svc.detail(svc.candidates("Ева Ланская")[0]["id"], personal=True)
        kpath = demo_root / lydia["path"]
        all_meta = list(state_store.read_state(demo_root, "person", lydia["id"])["facts"].values())
        _, hdr = storage.parse_record(kpath, kpath.read_bytes(), kinds={"person"})

        shared_meta = [m for m in all_meta if m["visibility"] == "shared"]
        personal_meta = [m for m in all_meta if m["visibility"] == "personal"]
        body = f"\n# {lydia['name']}\n"
        if shared_meta:
            body += "\n## Общие факты\n"
            for idx, meta in enumerate(shared_meta):
                payload = {k: meta[k] for k in people.FACT_FIELDS}
                body += "\n### Факт · Тест · общее\n" + people.format_marker(people.FACT_MARKER, payload) + f"\n> {meta['quote']}\n"
                if idx == 0:
                    body += (
                        "\nСтало\n"
                        + people.format_marker(people.VERSION_MARKER, {"id": meta["id"], "action": "observed"})
                        + f"\n> {meta['quote']}\n"
                    )
        if personal_meta:
            body += "\n## Личные наблюдения\n"
            for meta in personal_meta:
                payload = {k: meta[k] for k in people.FACT_FIELDS}
                body += "\n### Наблюдение · Тест · личное\n" + people.format_marker(people.FACT_MARKER, payload) + f"\n> {meta['quote']}\n"
        kpath.write_bytes(hdr + body.encode("utf-8"))
        state_store.state_path(demo_root, "person", lydia["id"]).unlink()

        lydia_legacy = svc.detail(lydia["id"], personal=True)
        self.assertEqual(len(lydia_legacy["facts"]), len(all_meta))

        res = lifecycle.merge_people(demo_root, lydia_legacy["id"], eva["id"], lydia_legacy["revision"], eva["revision"])
        self.assertEqual(res["transferredFacts"], 1)
        self.assertTrue((demo_root / res["archivedTo"]).is_file())

        after_public = svc.detail(lydia["id"], personal=False)
        after_private = svc.detail(lydia["id"], personal=True)
        self.assertEqual(len(after_private["facts"]), len(all_meta) + res["transferredFacts"])
        self.assertEqual(len(after_public["facts"]), len(shared_meta) + res["transferredFacts"])
        self.assertEqual(len({f["id"] for f in after_private["facts"]}), len(all_meta) + res["transferredFacts"])

        # Transferred fact is written as pure CommonMark + Settings/State/, never new legacy markers.
        keep_text = kpath.read_text(encoding="utf-8")
        self.assertEqual(keep_text.count(people.FACT_MARKER), len(all_meta))
        self.assertEqual(keep_text.count(people.VERSION_MARKER), 1)
        self.assertEqual(len(state_store.read_state(demo_root, "person", lydia["id"])["facts"]), 1)

        check = vault_check.check_vault(demo_root)
        self.assertEqual(check["status"], "ok", check)

    def test_edge_cases_bom_crlf_directions_task_archive_and_merge_conflicts(self):
        # 1. BOM + CRLF note rename + OKR citation preservation.
        dir_path = storage.create(self.root, "direction", "Стратегия")
        dir_rec = storage.read_record(dir_path)
        bom_note = storage.create(self.root, "note", "Метрика", "2026-11-10: измерили 42 %\n", direction=dir_rec["id"])
        bom_data = BOM_UTF8 + bom_note.read_bytes().replace(b"\n", b"\r\n")
        bom_note.write_bytes(bom_data)
        bom_rec = storage.read_record(bom_note)

        okr = KeyResults(self.root)
        kr = okr.create("Рост показателя", unit="%", objective="Цель", direction=dir_rec["id"], target=50)
        okr.measure(
            kr["id"],
            value=42,
            date="2026-11-10",
            source={"path": "Notes/Метрика.md", "line": bom_rec["body_start"], "quote": "42 %"},
            revision=kr["revision"],
        )

        renamed_note = lifecycle.rename_record(self.root, bom_rec["id"], bom_rec["revision"], "Новые замеры")
        moved_note = self.root / renamed_note["to"]
        moved_bytes = moved_note.read_bytes()
        self.assertTrue(moved_bytes.startswith(BOM_UTF8))
        self.assertIn(b"\r\n", moved_bytes)
        self.assertEqual(vault_check.check_vault(self.root)["status"], "ok")

        # 2. Source citation in OKR blocks archive/delete of cited note unless force=True.
        moved_rec = storage.read_record(moved_note)
        refs = lifecycle.find_references(self.root, moved_rec["id"])
        self.assertEqual(len(refs), 1)
        self.assertIn("source citation", refs[0]["reason"])
        with self.assertRaises(storage.ConflictError):
            lifecycle.archive_record(self.root, moved_rec["id"], moved_rec["revision"])

        # 3. Archive a task and verify relative links to project/direction update to ../../.
        proj_path = storage.create(self.root, "project", "Портал", direction=dir_rec["id"])
        proj_rec = storage.read_record(proj_path)
        task = Planning(self.root).create_task("Собрать макет", project=proj_rec["id"])
        archived_task = lifecycle.archive_record(self.root, task["id"], task["revision"])
        archived_task_text = (self.root / archived_task["to"]).read_text(encoding="utf-8")
        self.assertIn(f"../../Projects/{storage.quote(proj_path.name)}", archived_task_text)

        # 4. Rename direction and verify People/, Settings/Intake/, Home.md links + vault_check stay ok.
        intake_dir = self.root / "Settings/Intake"
        intake_dir.mkdir(parents=True, exist_ok=True)
        intake_rule_path = intake_dir / f"{dir_rec['id']}.md"
        dir_filename_q = storage.quote(dir_path.name)
        intake_rule_path.write_text(
            f'---\ndirection: "{dir_rec["id"]}"\nproject_fields: ["event"]\n'
            f'direction_fields: ["event", "desk"]\nperson_visibilities: ["shared"]\n---\n\n'
            f'Направление: [Карточка](../../Directions/{dir_filename_q}).\n',
            encoding="utf-8",
        )
        home_path = self.root / "Home.md"
        home_before = home_path.read_text(encoding="utf-8") if home_path.exists() else "# Главная\n"
        home_path.write_text(home_before + f"\n- [Направление](Directions/{dir_filename_q})\n", encoding="utf-8")

        inbox = Inbox(self.root)
        (self.root / "Inbox/note.txt").write_text("Мария отвечает за стратегию\n", encoding="utf-8")
        in_rev = inbox.preview("Inbox/note.txt")["revision"]
        p_res = inbox.process({
            "path": "Inbox/note.txt",
            "revision": in_rev,
            "person": {"name": "Мария Волкова", "new": True},
            "facts": [{"kind": "role", "direction": dir_rec["id"], "visibility": "shared", "line": 1, "text": "Мария отвечает за стратегию"}],
        })
        dir_renamed = lifecycle.rename_record(self.root, dir_rec["id"], dir_rec["revision"], "Стратегия 2027")
        self.assertIn(p_res["person"]["path"], dir_renamed["updatedLinks"])
        self.assertIn(f"Settings/Intake/{dir_rec['id']}.md", dir_renamed["updatedLinks"])
        self.assertIn("Home.md", dir_renamed["updatedLinks"])
        new_dir_q = storage.quote("Стратегия 2027.md")
        self.assertIn(f"../../Directions/{new_dir_q}", intake_rule_path.read_text(encoding="utf-8"))
        self.assertIn(f"Directions/{new_dir_q}", home_path.read_text(encoding="utf-8"))
        self.assertEqual(vault_check.check_vault(self.root)["status"], "ok")

        # 5. Cleared brain-plan-parent link does not trigger false reference after removal from plan.
        planning = Planning(self.root)
        plan = planning.create_plan("План очистки")
        t_parent = planning.create_task("Родитель")
        t_child = planning.create_task("Потомок")
        planning.add_task(plan["id"], t_parent["id"])
        planning.add_task(plan["id"], t_child["id"])
        plan = planning.view(plan["id"])
        p_set = set_parent(planning, plan["id"], t_child["id"], t_parent["id"], plan["revision"])
        set_parent(planning, plan["id"], t_child["id"], None, p_set["revision"])
        self.assertTrue(any(r["id"] == plan["id"] for r in lifecycle.find_references(self.root, t_parent["id"])))

        # 6. Merge people preserves editedInFile=True, team annotations, archive collisions, and rejects visibility mismatch.
        (self.root / "Inbox/note2.txt").write_text("М. Волкова любит тишину\n", encoding="utf-8")
        in_rev2 = inbox.preview("Inbox/note2.txt")["revision"]
        p2_res = inbox.process({
            "path": "Inbox/note2.txt",
            "revision": in_rev2,
            "person": {"name": "М. Волкова", "new": True},
            "facts": [{"kind": "observation", "direction": dir_rec["id"], "visibility": "personal", "line": 1, "text": "М. Волкова любит тишину"}],
        })
        p2_path = self.root / p2_res["person"]["path"]
        p2_path.write_text(p2_path.read_text(encoding="utf-8").replace("> М. Волкова любит тишину", "> Предпочитает тихий зал"), encoding="utf-8")

        teams = Teams(self.root)
        grp = teams.create("Аналитики", request_id="grp-annot")
        grp = teams.member(grp["id"], p2_res["personId"], present=True, revision=grp["revision"])
        grp_path = self.root / grp["path"]
        grp_text = grp_path.read_text(encoding="utf-8")
        marker = storage.id_marker("person", p2_res["personId"])
        grp_path.write_text(grp_text.replace("- [М. Волкова]", "- (ведущая) [М. Волкова]"), encoding="utf-8")

        # Pre-populate Archive/People/<p2 name> to test archive collision during merge_people.
        (self.root / "Archive/People").mkdir(parents=True, exist_ok=True)
        (self.root / "Archive/People" / p2_path.name).write_text("existing archive", encoding="utf-8")

        svc = People(self.root)
        merged = lifecycle.merge_people(
            self.root,
            p_res["personId"],
            p2_res["personId"],
            svc.detail(p_res["personId"])["revision"],
            svc.detail(p2_res["personId"])["revision"],
        )
        self.assertEqual(merged["archivedTo"], f"Archive/People/{p2_path.stem} (2).md")
        self.assertIn("(ведущая)", grp_path.read_text(encoding="utf-8"))
        priv = svc.detail(p_res["personId"], personal=True)
        edited_fact = next(f for f in priv["facts"] if f["text"] == "Предпочитает тихий зал")
        self.assertTrue(edited_fact["editedInFile"])
        self.assertEqual(vault_check.check_vault(self.root)["status"], "ok")

        # Visibility mismatch on identical source fact raises ConflictError without modifying files.
        p3 = teams.create_person("Дубль видимости", request_id="p3-vis")
        with storage.write_lock(self.root):
            svc.apply(
                {"id": p3["id"]},
                {"id": p_res["source"]["id"], "path": p_res["source"]["path"]},
                [{"kind": "role", "direction": dir_rec["id"], "visibility": "personal", "line": 1, "text": "Мария отвечает за стратегию"}],
            )
        with self.assertRaises(storage.ConflictError):
            lifecycle.merge_people(
                self.root,
                p_res["personId"],
                p3["id"],
                svc.detail(p_res["personId"])["revision"],
                svc.detail(p3["id"])["revision"],
            )

        # Missing ID raises FileNotFoundError; wrong-type ID raises ValueError.
        with self.assertRaises(FileNotFoundError):
            lifecycle.delete_record(self.root, "missing-id", "0" * 64)
        with self.assertRaises(ValueError):
            lifecycle.rename_record(self.root, p_res["personId"], svc.detail(p_res["personId"])["revision"], "Имя")
