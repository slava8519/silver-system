"""Wave 5 verification: unified migrate-state --apply --strip-markdown across all Group A & Group B domains."""

from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from second_brain import (
    archive_reader,
    cycle_snapshots,
    cycles,
    dependencies,
    gantt,
    gantt_core,
    history_archive,
    inbox_core,
    okr,
    okr_links,
    people,
    plan_core,
    planning,
    project_updates,
    report_sources,
    reports,
    search,
    state_migrate,
    state_store,
    storage,
    teams,
    vault_check,
)
from second_brain.batch import Batch
from second_brain.inbox import Inbox


class Wave5FullMigrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        self.it_dir = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        self.personal_dir = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]
        self.perfume_dir = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]
        self.planning = planning.Planning(self.root)
        self.okr = okr.KeyResults(self.root)
        self.cycles = cycles.Cycles(self.root)
        self.teams = teams.Teams(self.root)

    def _build_full_legacy_vault(self):
        # 1. Source note
        note_path = storage.create(
            self.root, "note", "Протокол",
            "2026-11-20 — ускорили сервис до 120 мс.\n2024-02-10 — утвердили стартовую схему.\n",
            direction=self.it_dir,
        )
        note_rec = storage.read_record(note_path)
        note_rel = note_path.relative_to(self.root).as_posix()
        src_recent = {
            "path": note_rel, "line": note_rec["body_start"], "id": note_rec["id"],
            "ref": hashlib.sha256("2026-11-20 — ускорили сервис до 120 мс.".encode()).hexdigest(),
            "quote": "2026-11-20 — ускорили сервис до 120 мс.",
        }

        # 2. Project with compact <!-- brain-entry --> + <!-- /brain-project-section --> + cited body line + legacy history archive
        proj_path = storage.create(self.root, "project", "Платформа релизов", "Ключевой вывод релиза.\n", direction=self.it_dir)
        proj_rec = storage.read_record(proj_path)
        proj_id = proj_rec["id"]
        proj_rel = proj_path.relative_to(self.root).as_posix()

        note_line = note_rec["body_start"]
        eid = "ev_legacy000001"
        ev_text = "Ускорили сервис до 120 мс."
        ev_footer = f"2026-11-20 · {storage.markdown_link(f'Источник, строка {note_line}', note_path, proj_path.parent)}"
        state_store.write_domains(self.root, "project", proj_id, {
            "entries": {
                eid: {
                    "field": "event", "author": "ai", "updated": "2026-11-20T10:00:00+00:00",
                    "date": "2026-11-20", "sources": [src_recent], "footer": ev_footer,
                    "digest": project_updates._digest(ev_text + "\0" + ev_footer),
                }
            }
        })
        proj_path.write_text(
            proj_path.read_text(encoding="utf-8").replace(
                "Ключевой вывод релиза.\n",
                f"## Последнее\n\n<!-- brain-entry: {eid} -->\n{ev_text}\n{ev_footer}\n<!-- /brain-project-section -->\n\n## Заметки\nКлючевой вывод релиза.\n",
                1,
            ),
            encoding="utf-8",
        )
        proj_lines = proj_path.read_text(encoding="utf-8").splitlines()
        cited_proj_line = proj_lines.index("Ключевой вывод релиза.") + 1

        # Add legacy Archive/ProjectHistory/ with <!-- brain-history-origin: --> and <!-- brain-project-entry: -->
        lp_rev = storage.read_record(proj_path)["revision"]
        arc_rel = f"Archive/ProjectHistory/{archive_reader.owner_folder(proj_id)}/2024-Q1-{lp_rev}.md"
        arc_path = self.root / arc_rel
        arc_path.parent.mkdir(parents=True, exist_ok=True)
        arc_footer = f"2024-02-10 · {storage.markdown_link(f'Источник, строка {note_line + 1}', note_path, arc_path.parent)}"
        arc_ev_text = "Утвердили стартовую схему."
        arc_ev_meta = {
            "author": "ai", "updated": "2024-02-10T10:00:00+00:00", "date": "2024-02-10",
            "sources": [{
                "path": note_rel, "line": note_rec["body_start"] + 1, "id": note_rec["id"],
                "ref": hashlib.sha256("2024-02-10 — утвердили стартовую схему.".encode()).hexdigest(),
                "quote": "2024-02-10 — утвердили стартовую схему.",
            }],
            "footer": arc_footer,
            "digest": project_updates._digest(arc_ev_text + "\0" + arc_footer),
        }
        arc_entry_block = (
            f"{project_updates._ENTRY}{storage.comment_json(arc_ev_meta)} -->\n"
            f"{arc_ev_text}\n"
            f"{project_updates._LINKS}\n"
            f"{arc_footer}\n"
            f"{project_updates._END}\n"
        )
        arc_origin = {
            "id": proj_id, "path": proj_rel, "revision": lp_rev,
            "ranges": [{
                "section": "Последнее", "start": 20, "end": 24, "archiveStart": 6,
                "sha256": hashlib.sha256(arc_entry_block.encode("utf-8")).hexdigest(),
            }],
            "originalLines": {},
        }
        arc_raw = (
            f"{archive_reader.ORIGIN}{storage.comment_json(arc_origin)} -->\n"
            f"# Платформа релизов · 2024-Q1\n\n## Последнее\n\n"
            f"{arc_entry_block}"
            f"{project_updates._SECTION_END}\n"
        ).encode("utf-8")
        arc_path.write_bytes(arc_raw)
        arc_ptr = {
            "path": arc_rel, "sha256": hashlib.sha256(arc_raw).hexdigest(),
            "plan": "c" * 64, "entries": 1, "parts": 1,
        }
        proj_path.write_text(
            proj_path.read_text(encoding="utf-8")
            + f"\n## Архив истории\n\n[2024-Q1](../{arc_rel})\n"
            + f"{archive_reader.POINTER}{storage.comment_json(arc_ptr)} -->\n",
            encoding="utf-8",
        )

        # 3. Legacy finalized Report citing the line in proj_path AFTER <!-- brain-entry: --> (line will shift!)
        tmpl = reports.save_template(
            self.root, title="Статус", audience="Команда", guidance="Кратко", body="## Итог\n"
        )
        verified_rep_src, = report_sources.verify(
            self.root, [{"path": proj_rel, "line": cited_proj_line, "quote": "Ключевой вывод релиза."}]
        )
        rep_id = "legacy-final-report-1"
        rep_path = self.root / "Reports" / "Выпуск статус.md"
        rep_body = (
            "## Итог\nПодтверждён ключевой вывод релиза.\n\n"
            f"{reports._FOOTER}\n"
            f"Шаблон выпуска — [{tmpl['title']} · v{tmpl['version']}](../{tmpl['path']})\n\n"
            "## Основания выпуска\n\n"
            + "\n".join(reports._source_rows(self.root, [verified_rep_src], "ru", legacy=True)[2:])
            + f"\n{reports._END}\n"
        )
        rep_header = (
            "---\n"
            "type: report_issue\nschema_version: 1\n"
            f'id: "{rep_id}"\ntitle: "Выпуск статус"\n'
            f'template_id: "{tmpl["id"]}"\ntemplate_version: "{tmpl["version"]}"\n'
            'editorial_status: "final"\nfinalized_at: "2026-11-21T10:00:00+00:00"\n'
            "---\n"
        )
        rep_path.write_text(rep_header + rep_body, encoding="utf-8")
        rep_rec, _ = storage._parse_record(
            rep_path, rep_path.read_bytes(), kinds=("report_issue",), optional_scalars=storage.REPORT_ISSUE_FIELDS
        )
        v1_seal = reports._approval_hash(rep_rec, rep_rec["body"])
        rep_path.write_text(rep_header[:-4] + f'finalized_hash: "{v1_seal}"\n---\n' + rep_body, encoding="utf-8")

        # 4. Active Plan + OKR + Tasks (with legacy brain-gantt, plan-members, okr-projects, brain-predecessors)
        plan = self.planning.create_plan("Q4 2026")
        obj = self.okr.create_objective("Скорость", plan_id=plan["id"], direction=self.it_dir)
        t1 = self.planning.create_task("Профилирование", project=proj_id, due="2026-12-05")
        t2 = self.planning.create_task("Оптимизация", project=proj_id, due="2026-12-10")
        kr = self.okr.create("Задержка API", objective_id=obj["id"], unit="мс", target=150, task_ids=[t1["id"], t2["id"]])
        self.planning.add_task(plan["id"], t1["id"])
        self.planning.add_task(plan["id"], t2["id"])
        # Convert plan, kr, t1, t2 back to legacy comments & remove their Settings/State files
        for kind_k, eid_k in (("plan", plan["id"]), ("key_result", kr["id"]), ("task", t1["id"]), ("task", t2["id"])):
            state_store.delete_state(self.root, kind_k, eid_k)
        plan_path = self.root / plan["path"]
        plan_path.write_text(
            plan_path.read_text(encoding="utf-8").split("## Работы в плане")[0]
            + "## Работы в плане\n\n<!-- plan-members -->\n"
            + f"- [{t1['title']}](../{t1['path']}) <!-- task-id: {t1['id']} -->\n"
            + f"- [{t2['title']}](../{t2['path']}) <!-- task-id: {t2['id']} -->\n"
            + "<!-- /plan-members -->\n",
            encoding="utf-8",
        )
        kr_path = self.root / kr["path"]
        kr_path.write_text(
            kr_path.read_text(encoding="utf-8").split("## Работы")[0]
            + "## Работы\n\n<!-- plan-members -->\n"
            + f"- [{t1['title']}](../../{t1['path']}) <!-- task-id: {t1['id']} -->\n"
            + f"- [{t2['title']}](../../{t2['path']}) <!-- task-id: {t2['id']} -->\n"
            + "<!-- /plan-members -->\n\n## Связанные проекты\n\n<!-- okr-projects -->\n"
            + f"- [Платформа релизов](../../{proj_rel}) <!-- project-id: {proj_id} -->\n"
            + "<!-- /okr-projects -->\n\n## История связей\n\n<!-- okr-links-history -->\n"
            + "- 2026-11-20T10:00:00+00:00 · Добавлена связь с проектом\n"
            + "<!-- /okr-links-history -->\n",
            encoding="utf-8",
        )
        t2_path = self.root / t2["path"]
        g_meta = {
            "author": "manual", "updated": "2026-11-20T10:00:00+00:00",
            "date": None, "sources": [], "digest": gantt_core._digest("Работа идёт по плану.\0"),
            "footerDigest": gantt_core._digest(""),
        }
        t2_path.write_text(
            t2_path.read_text(encoding="utf-8")
            + "\n## Зависимости\n\n<!-- brain-predecessors -->\n"
            + f"- [{t1['title']}]({Path(t1['path']).name}) <!-- predecessor-id: {t1['id']} -->\n"
            + "<!-- /brain-predecessors -->\n"
            + "\n## Коротко\n\n"
            + f"{gantt_core._OPEN}{storage.comment_json(g_meta)} -->\n"
            + "Работа идёт по плану.\n"
            + f"{gantt_core._REFS}\n"
            + f"{gantt_core._END}\n",
            encoding="utf-8",
        )

        # 5. Archived task in Archive/Tasks/ with legacy <!-- brain-gantt -->
        arc_task_dir = self.root / "Archive/Tasks"
        arc_task_dir.mkdir(parents=True, exist_ok=True)
        arc_task_path = arc_task_dir / "Архивная задача.md"
        arc_task_path.write_text(
            '---\ntype: task\nschema_version: 1\nid: "arc-task-1"\ntitle: "Архивная задача"\n'
            f'direction: "{self.perfume_dir}"\n---\n\n## Коротко\n\n'
            + f"{gantt_core._OPEN}{storage.comment_json(g_meta)} -->\n"
            + "Работа идёт по плану.\n"
            + f"{gantt_core._REFS}\n"
            + f"{gantt_core._END}\n",
            encoding="utf-8",
        )

        # 6. Closed Plan with legacy <!-- brain-cycle: --> and <!-- brain-cycle-row: -->
        closed_plan = self.planning.create_plan("Q3 2026")
        ct = self.planning.create_task("Сборка Q3", direction=self.personal_dir, due="2026-09-20")
        self.planning.add_task(closed_plan["id"], ct["id"])
        self.cycles.close(closed_plan["id"], self.cycles.preview(closed_plan["id"])["revision"])
        cp_path, _, cp_rec, cp_header = self.planning._find("plan", closed_plan["id"])
        cp_snap = state_store.read_state(self.root, "plan", closed_plan["id"])["closedSnapshot"]
        state_store.delete_state(self.root, "plan", closed_plan["id"])
        cp_meta, cp_rows = cp_snap["meta"], cp_snap["rows"]
        cp_legacy_body = (
            "\n## Итог цикла\n\n"
            + f"{cycle_snapshots._META}{storage.comment_json(cp_meta)} -->\n"
            + f"{cycle_snapshots._TABLE}\n{cycle_snapshots._DIVIDER}\n"
            + "\n".join(
                f"{cycle_snapshots._cells(r)}{cycle_snapshots._ROW}{storage.comment_json(r)} --> |"
                for r in cp_rows
            )
            + f"\n{cycle_snapshots._END}\n"
        )
        cp_path.write_bytes(cp_header + cp_legacy_body.encode("utf-8"))

        # 7. People/ + People/Groups/ + Settings/Owner.md + Sources/Processed/ (legacy comments)
        inbox_file = self.root / "Inbox" / "Синк парфюмерия.md"
        inbox_text = "Елена ведёт дегустации.\nПроверить формулу 2.\n"
        inbox_file.write_text(inbox_text, encoding="utf-8")
        inbox_rev = hashlib.sha256(inbox_text.encode("utf-8")).hexdigest()
        res_in = Inbox(self.root).process({
            "path": "Inbox/Синк парфюмерия.md", "revision": inbox_rev,
            "person": {"new": True, "name": "Елена"},
            "facts": [{"kind": "role", "visibility": "shared", "direction": self.perfume_dir,
                       "line": 1, "text": "ведёт дегустации"}],
            "remaining": "queue",
        })
        Batch(self.root).apply({
            "path": "Inbox/Синк парфюмерия.md", "revision": inbox_rev,
            "actions": [{"kind": "context", "line": 2, "quote": "Проверить формулу 2."}],
        })
        # Convert Elena + receipt back to legacy HTML comments!
        elena_id = res_in["personId"]
        elena_path = self.root / res_in["person"]["path"]
        elena_facts = state_store.read_state(self.root, "person", elena_id)["facts"]
        state_store.delete_state(self.root, "person", elena_id)
        f_meta = next(iter(elena_facts.values()))
        f_core = {k: f_meta[k] for k in people._FACT_FIELDS}
        elena_header = elena_path.read_text(encoding="utf-8").split("---\n", 2)
        elena_path.write_text(
            f"---\n{elena_header[1]}---\n# Елена\n\n### Роль · Парфюмерия · общее\n"
            + f"{people._FACT}{storage.comment_json(f_core)} -->\n"
            + f"> {f_core['quote']}\n\n"
            + f"[Направление](../Directions/%D0%9F%D0%B0%D1%80%D1%84%D1%8E%D0%BC%D0%B5%D1%80%D0%B8%D1%8F.md) · "
            + f"[Источник, строка 1](../Sources/Originals/{inbox_rev}.md)\n",
            encoding="utf-8",
        )
        receipt_path = self.root / res_in["processedPath"]
        rec_state = state_store.read_state(self.root, "receipt", inbox_rev)
        state_store.delete_state(self.root, "receipt", inbox_rev)
        receipt_path.write_text(
            receipt_path.read_text(encoding="utf-8")
            + f"<!-- person-id: {elena_id} -->\n"
            + f"<!-- fact-id: {f_core['id']} -->\n"
            + "".join(f"{inbox_core._MARKER}{storage.comment_json(ev)} -->\n" for ev in rec_state["events"]),
            encoding="utf-8",
        )

        # Team + Owner with legacy markers
        team = self.teams.create("Команда НТ", request_id="team-wave5")
        self.teams.member(team["id"], elena_id, present=True, revision=team["revision"])
        self.teams.set_context(owner=elena_id, team=team["id"], revision=self.teams.context()["revision"])
        state_store.delete_state(self.root, "team", team["id"])
        state_store.delete_state(self.root, "owner", "profile")
        team_path = self.root / team["path"]
        team_path.write_text(
            team_path.read_text(encoding="utf-8").split("## Участники")[0]
            + "## Участники\n\n<!-- team-members -->\n"
            + f"- [Елена](../{elena_path.name}) <!-- person-id: {elena_id} -->\n"
            + "<!-- /team-members -->\n\n## История изменений\n\n<!-- people-history -->\n"
            + "- 2026-11-20T10:00:00+00:00 · Добавлена Елена\n<!-- /people-history -->\n",
            encoding="utf-8",
        )
        owner_path = self.root / teams._PROFILE
        owner_path.write_text(
            "# Профиль владельца\n\n## Контекст для ИИ\n\n<!-- owner-context -->\n"
            + f"Моя карточка — [Елена](../{res_in['person']['path']}) <!-- owner-id: {elena_id} -->\n"
            + f"Моя команда — [Команда НТ](../{team['path']}) <!-- team-id: {team['id']} -->\n"
            + "<!-- /owner-context -->\n\n## История изменений\n\n<!-- people-history -->\n"
            + "- 2026-11-20T10:00:00+00:00 · Выбран владелец\n<!-- /people-history -->\n",
            encoding="utf-8",
        )

        return {
            "proj_id": proj_id, "proj_path": proj_path, "arc_rel": arc_rel,
            "rep_id": rep_id, "rep_path": rep_path,
            "plan_id": plan["id"], "kr_id": kr["id"], "t1_id": t1["id"], "t2_id": t2["id"],
            "closed_plan_id": closed_plan["id"], "elena_id": elena_id,
            "team_id": team["id"], "inbox_rev": inbox_rev,
        }

    def test_full_migration_strips_every_engine_comment_rebinds_and_reseals(self):
        ctx = self._build_full_legacy_vault()
        # Sanity: legacy vault is valid BEFORE migration
        pre_check = vault_check.check_vault(self.root)
        self.assertEqual(pre_check["status"], "ok", pre_check)

        # Dry-run preview
        dry = state_migrate.migrate_state(self.root, apply=False, strip_markdown=True)
        self.assertEqual(dry["stripSkipped"], [])
        self.assertGreater(dry["totalMarkers"], 0)
        self.assertGreaterEqual(dry["citationsToRebind"], 1)
        for key in ("entries", "linkSections", "ganttEntries", "personFacts",
                    "reportSources", "closedSnapshots", "receipts", "historyArchives"):
            self.assertGreater(dry["markersByDomain"][key], 0, f"Expected markers for {key}")

        # Apply full migration
        applied = state_migrate.migrate_state(self.root, apply=True, strip_markdown=True)
        self.assertEqual(applied["stripSkipped"], [])
        self.assertEqual(applied["markdownFilesStripped"], dry["markdownFilesToStrip"])
        self.assertEqual(applied["citationsRebound"], dry["citationsToRebind"])

        # Strict ZERO HTML comments across EVERY Markdown file in the entire vault!
        for md in sorted(self.root.rglob("*.md")):
            if any(part.startswith(".") for part in md.relative_to(self.root).parts):
                continue
            text = md.read_text(encoding="utf-8")
            self.assertNotIn("<!--", text, f"Leftover HTML comment in {md.relative_to(self.root)}")

        # Idempotent second dry-run
        second = state_migrate.migrate_state(self.root, apply=False, strip_markdown=True)
        self.assertEqual(second["totalMarkers"], 0)
        self.assertEqual(second["stripSkipped"], [])
        self.assertEqual(second["stateFilesToWrite"], 0)
        self.assertEqual(second["markdownFilesToStrip"], 0)

        # Full vault_check passes with ZERO issues!
        post_check = vault_check.check_vault(self.root)
        self.assertEqual(post_check["status"], "ok", post_check)
        self.assertEqual(post_check["issues"]["total"], 0)

        # Finalized report is STILL verified final AND its rebound citation resolves!
        rep_view = reports.get_issue(self.root, ctx["rep_id"])
        self.assertEqual(rep_view["editorialStatus"], "final")
        self.assertNotIn("approvalState", rep_view)
        src_resolved = reports.read_issue_source(self.root, ctx["rep_id"], 0)
        self.assertTrue(src_resolved["available"])
        self.assertEqual(src_resolved["quote"], "Ключевой вывод релиза.")

        # All domains read back cleanly!
        self.assertEqual(len(self.okr.board(ctx["closed_plan_id"])["items"]), 1)
        self.assertTrue(self.okr.board(ctx["closed_plan_id"])["historical"])
        self.assertEqual(len(self.okr.board(ctx["plan_id"])["items"]), 2)
        self.assertEqual(dependencies.Dependencies(self.root).links(ctx["t2_id"])["predecessors"][0]["id"], ctx["t1_id"])
        self.assertEqual(gantt.Gantt(self.root).detail(ctx["t2_id"])["brief"]["text"], "Работа идёт по плану.")
        self.assertEqual(len(people.People(self.root).detail(ctx["elena_id"], personal=True)["facts"]), 1)
        self.assertEqual([m["id"] for m in self.teams.show(ctx["team_id"])["members"]], [ctx["elena_id"]])
        self.assertEqual(self.teams.context()["owner"]["id"], ctx["elena_id"])
        self.assertTrue(search.search(self.root, "стартовую схему", history=True))
        self.assertTrue(state_store.read_archive_state(self.root, "task", "arc-task-1")["ganttEntries"])
        self.assertTrue(state_store.read_archive_state(self.root, "history", archive_reader.archive_state_key(ctx["arc_rel"])))

    def test_state_only_mode_preserves_vault_check_integrity(self):
        self._build_full_legacy_vault()
        res = state_migrate.migrate_state(self.root, apply=True, strip_markdown=False)
        self.assertGreater(res["stateFilesWritten"], 0)
        self.assertEqual(res["markdownFilesStripped"], 0)
        chk = vault_check.check_vault(self.root)
        self.assertEqual(chk["status"], "ok", chk)
        self.assertEqual(chk["issues"]["total"], 0)


if __name__ == "__main__":
    unittest.main()
