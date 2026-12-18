"""Wave 4 verification: 100% pure CommonMark for Reports/, closed Plans/, Sources/Processed/, and Archive/*History/."""

from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from second_brain.core import (
    archive_reader,
    state_store,
    storage,
)
from second_brain.vault import api as history_archive
from second_brain.projects import api as project_updates
from second_brain.inbox.api import Batch, Inbox
from second_brain.okr.api import KeyResults
from second_brain.people import api as people
from second_brain.planning import cycles
from second_brain.work import cycle_snapshots
from second_brain.planning.api import Planning
from second_brain.reports import reports
from second_brain.search import api as search

if __package__:
    from .state_test_helpers import delete_state
else:
    from state_test_helpers import delete_state
from second_brain.vault.api import check_vault


class Wave4SealedDomainsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        self.it_dir = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        self.personal_dir = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]
        self.perfume_dir = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]

    def _assert_no_html_comments(self, *paths: Path):
        for path in paths:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("<!--", text, f"HTML comment leaked into {path.relative_to(self.root)}")
            self.assertNotIn("-->", text, f"HTML comment close leaked into {path.relative_to(self.root)}")

    def test_reports_pure_commonmark_tamper_detection_and_legacy_fallback(self):
        note = storage.create(self.root, "note", "Заметка ИТ", "2026-11-20 — внедрили мониторинг.\n")
        note_line = storage.read_record(note)["body_start"]
        src = [{"path": note.relative_to(self.root).as_posix(), "line": note_line, "quote": "внедрили мониторинг."}]

        tmpl = reports.save_template(
            self.root,
            title="Статус",
            audience="Владелец",
            guidance="Кратко по делу.",
            body="## Главное\n",
        )
        issue = reports.save_issue(
            self.root,
            title="Итоги ИТ",
            body="## Главное\nМониторинг работает стабильно.\n",
            template_id=tmpl["id"],
            template_version=tmpl["version"],
            sources=src,
            request_id="wave4-report-1",
        )
        issue_path = self.root / issue["path"]
        self._assert_no_html_comments(issue_path)

        fin_resp = reports.finalize_issue(self.root, issue["id"], revision=issue["revision"])
        self.assertEqual(fin_resp["editorialStatus"], "final")
        finalized = reports.get_issue(self.root, issue["id"])
        self.assertEqual(finalized["editorialStatus"], "final")
        self.assertNotIn("approvalState", finalized)
        self._assert_no_html_comments(issue_path)

        # State JSON stores structured sources
        st_path = state_store.state_path(self.root, "report_issue", issue["id"])
        self.assertTrue(st_path.is_file())
        st_data = json.loads(st_path.read_text(encoding="utf-8"))
        self.assertEqual(len(st_data["sources"]), 1)

        # Clean vault_check
        self.assertEqual(check_vault(self.root)["status"], "ok")

        # Tampering Markdown body invalidates v2 seal
        saved_md = issue_path.read_bytes()
        issue_path.write_text(issue_path.read_text(encoding="utf-8").replace("стабильно", "иначе"), encoding="utf-8")
        tampered_md = reports.get_issue(self.root, issue["id"])
        self.assertEqual(tampered_md["approvalState"], "changed")
        self.assertEqual(tampered_md["editorialStatus"], "draft")
        issue_path.write_bytes(saved_md)
        self.assertEqual(reports.get_issue(self.root, issue["id"])["editorialStatus"], "final")

        # Tampering Settings/State/reports/<id>.json also invalidates v2 seal
        saved_state = st_path.read_bytes()
        tampered_json = json.loads(saved_state.decode("utf-8"))
        tampered_json["sources"][0]["claim"] = "Подмена"
        st_path.write_text(json.dumps(tampered_json, ensure_ascii=False), encoding="utf-8")
        tampered_st = reports.get_issue(self.root, issue["id"])
        self.assertEqual(tampered_st["approvalState"], "changed")
        self.assertEqual(tampered_st["editorialStatus"], "draft")
        st_path.write_bytes(saved_state)
        self.assertEqual(reports.get_issue(self.root, issue["id"])["editorialStatus"], "final")

        # Legacy v1 finalized report (with HTML comments & no state JSON) still verifies cleanly
        legacy_id = "legacy-report-v1"
        legacy_path = self.root / "Reports" / "Архивный отчёт.md"
        legacy_src = st_data["sources"][0]
        legacy_body = (
            "## Главное\nСтарый выпуск.\n\n"
            + reports._FOOTER + "\n"
            + f"Шаблон выпуска — [{tmpl['title']} · v{tmpl['version']}](../{tmpl['path']})\n\n"
            + "## Основания выпуска\n\n"
            + f"- [Заметка ИТ, строка {note_line}](../Notes/%D0%97%D0%B0%D0%BC%D0%B5%D1%82%D0%BA%D0%B0%20%D0%98%D0%A2.md) "
            + f"— «внедрили мониторинг.»\n"
            + f"{reports._SOURCE}{storage.comment_json(legacy_src)} -->\n"
            + reports._END + "\n"
        )
        legacy_header = (
            "---\n"
            "type: report_issue\n"
            "schema_version: 1\n"
            f'id: "{legacy_id}"\n'
            'title: "Архивный отчёт"\n'
            f'template_id: "{tmpl["id"]}"\n'
            f'template_version: "{tmpl["version"]}"\n'
            'editorial_status: "final"\n'
            'finalized_at: "2026-11-20T12:00:00+00:00"\n'
            "---\n"
        )
        legacy_path.write_text(legacy_header + legacy_body, encoding="utf-8")
        rec, _ = storage.parse_record(
            legacy_path, legacy_path.read_bytes(),
            kinds=("report_issue",), optional_scalars=storage.REPORT_ISSUE_FIELDS,
        )
        seal_v1 = reports._approval_hash(rec, rec["body"])
        sealed_header = legacy_header[:-4] + f'finalized_hash: "{seal_v1}"\n---\n'
        legacy_path.write_text(sealed_header + legacy_body, encoding="utf-8")
        legacy_view = reports.get_issue(self.root, legacy_id)
        self.assertEqual(legacy_view["editorialStatus"], "final")
        self.assertNotIn("approvalState", legacy_view)
        self.assertEqual(len(legacy_view["sources"]), 1)

    def test_closed_plan_pure_commonmark_tamper_and_legacy_fallback(self):
        plan_svc = Planning(self.root)
        kr_svc = KeyResults(self.root)
        cyc_svc = cycles.Cycles(self.root)

        proj = storage.read_record(storage.create(self.root, "project", "Релиз API", direction=self.it_dir))["id"]
        task_it = plan_svc.create_task("Собрать релиз", project=proj, due="2026-12-05")
        task_perf = plan_svc.create_task("Протестировать аккорд", direction=self.perfume_dir, due="2026-12-06")
        plan = plan_svc.create_plan("Декабрь 2026")
        plan_svc.add_task(plan["id"], task_it["id"])
        plan_svc.add_task(plan["id"], task_perf["id"])
        obj = kr_svc.create_objective("Ускорить выпуск", plan_id=plan["id"], direction=self.it_dir)
        kr = kr_svc.create("Время выкладки", objective_id=obj["id"], unit="мин", target=10, task_ids=[task_it["id"]])
        note = storage.create(self.root, "note", "Протокол замера", "Замер составил 8 мин.")
        kr_svc.measure(
            kr["id"], value=8, date="2026-11-29",
            source={"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]},
            revision=kr["revision"],
        )

        preview = cyc_svc.preview(plan["id"])
        cyc_svc.close(plan["id"], preview["revision"])
        plan_path = self.root / plan["path"]
        self._assert_no_html_comments(plan_path)
        self.assertEqual(check_vault(self.root)["status"], "ok")

        # Tampering rendered Markdown row raises ConflictError
        orig_md = plan_path.read_bytes()
        plan_path.write_text(plan_path.read_text(encoding="utf-8").replace("2026-12-05", "2026-12-19"), encoding="utf-8")
        with self.assertRaises(storage.ConflictError):
            kr_svc.board(plan["id"])
        plan_path.write_bytes(orig_md)

        # Tampering Settings/State/plans/<id>.json["closedSnapshot"] raises ConflictError
        st_path = state_store.state_path(self.root, "plan", plan["id"])
        orig_st = st_path.read_bytes()
        bad_st = json.loads(orig_st.decode("utf-8"))
        bad_st["closedSnapshot"]["rows"][0]["due"] = "2026-12-19"
        st_path.write_text(json.dumps(bad_st, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(storage.ConflictError):
            kr_svc.board(plan["id"])
        st_path.write_bytes(orig_st)

        # Legacy closed plan (HTML comments, no closedSnapshot in state) still reads cleanly
        snap = json.loads(orig_st.decode("utf-8"))["closedSnapshot"]
        legacy_plan = plan_svc.create_plan("Легаси квартал")
        lp_path, _, lp_rec, header = plan_svc.find("plan", legacy_plan["id"])
        legacy_meta = {**snap["meta"], "id": legacy_plan["id"]}
        legacy_rows = snap["rows"]
        seal = cycles.snapshot_digest([legacy_meta, legacy_rows])
        patched_header = storage.patch_header(header, lp_rec, {
            "status": "closed",
            "closed_at": legacy_meta["closedAt"],
            cycles.CYCLE_SEAL: seal,
        })
        proj_lines = cycle_snapshots.project_lines(legacy_meta, legacy=True)
        okr_lines = cycle_snapshots.okr_lines(legacy_meta, legacy_rows, legacy=True)
        legacy_block = (
            f"\n## Итог цикла\n\n"
            + ("\n".join(proj_lines) + "\n" if proj_lines else "")
            + ("\n".join(okr_lines) + "\n" if okr_lines else "")
            + f"{cycles.SNAPSHOT_META}{storage.comment_json(legacy_meta)} -->\n"
            + f"{cycles.SNAPSHOT_TABLE}\n{cycles.SNAPSHOT_DIVIDER}\n"
            + "\n".join(
                f"{cycle_snapshots.row_cells(r)}{cycles.SNAPSHOT_ROW}{storage.comment_json(r)} --> |"
                for r in legacy_rows
            )
            + f"\n{cycles.SNAPSHOT_END}\n"
        )
        lp_path.write_bytes(patched_header + (lp_rec["body"] + legacy_block).encode("utf-8"))
        legacy_board = kr_svc.board(legacy_plan["id"])
        self.assertTrue(legacy_board["historical"])
        self.assertEqual(len(legacy_board["items"]), 2)

    def test_processed_receipts_pure_commonmark_and_legacy_fallback(self):
        inbox_svc = Inbox(self.root)
        batch_svc = Batch(self.root)

        # 1. Person intake with manual remainder -> pure CommonMark receipt
        p_file = self.root / "Inbox" / "Встреча парфюмерия.md"
        p_text = "Мария подбирает амбру.\nУточнить поставку флаконов.\n"
        p_file.write_text(p_text, encoding="utf-8")
        p_rev = hashlib.sha256(p_text.encode("utf-8")).hexdigest()
        res1 = inbox_svc.process({
            "path": "Inbox/Встреча парфюмерия.md",
            "revision": p_rev,
            "person": {"new": True, "name": "Мария"},
            "facts": [{"kind": "role", "visibility": "shared", "direction": self.perfume_dir,
                       "line": 1, "text": "подбирает амбру"}],
            "remaining": "queue",
        })
        receipt1 = self.root / res1["processedPath"]
        self._assert_no_html_comments(receipt1)
        st1 = state_store.read_state(self.root, "receipt", p_rev)
        self.assertEqual(st1["participants"], [res1["personId"]])
        self.assertEqual(len(st1["facts"]), 1)
        self.assertEqual(st1["remaining"]["lines"], [2])

        # Finish remaining via batch
        pending = batch_svc.pending()
        self.assertEqual(len(pending), 1)
        res_b = batch_svc.apply({
            "path": pending[0]["path"],
            "revision": p_rev,
            "actions": [{"kind": "context", "line": 2, "quote": "Уточнить поставку флаконов."}],
        })
        self.assertEqual(res_b["check"]["status"], "ok")
        self._assert_no_html_comments(receipt1)
        self.assertEqual(check_vault(self.root)["status"], "ok")

        # 2. Legacy receipt (HTML comments only, NO state JSON) still works & prevents recreating deleted person
        l_file = self.root / "Inbox" / "Легаси встреча.md"
        l_text = "Олег ведёт домашний бюджет.\n"
        l_file.write_text(l_text, encoding="utf-8")
        l_rev = hashlib.sha256(l_text.encode("utf-8")).hexdigest()
        res_l = inbox_svc.process({
            "path": "Inbox/Легаси встреча.md",
            "revision": l_rev,
            "person": {"new": True, "name": "Олег"},
            "facts": [{"kind": "role", "visibility": "shared", "direction": self.personal_dir,
                       "line": 1, "text": "ведёт домашний бюджет"}],
        })
        receipt_l = self.root / res_l["processedPath"]
        st_l = state_store.read_state(self.root, "receipt", l_rev)
        delete_state(self.root, "receipt", l_rev)
        legacy_lines = [f"<!-- fact-id: {fid} -->\n" for fid in st_l["facts"]]
        receipt_l.write_text(receipt_l.read_text(encoding="utf-8") + "".join(legacy_lines), encoding="utf-8")
        (self.root / res_l["person"]["path"]).unlink()
        with self.assertRaises(storage.ConflictError):
            inbox_svc.process({
                "path": "Inbox/Легаси встреча.md",
                "revision": l_rev,
                "person": {"new": True, "name": "Олег"},
                "facts": [{"kind": "role", "visibility": "shared", "direction": self.personal_dir,
                           "line": 1, "text": "ведёт домашний бюджет"}],
            })

    def test_archive_history_project_and_direction_pure_commonmark_tamper_and_legacy_fallback(self):
        note = storage.create(
            self.root, "note", "Основание",
            "2024-02-10 — утвердили состав композиции.\n2024-03-15 — перевели сервисы на новую схему.\n",
        )
        note_line = storage.read_record(note)["body_start"]
        src_p = [{"path": note.relative_to(self.root).as_posix(), "line": note_line,
                  "quote": "2024-02-10 — утвердили состав композиции."}]
        src_d = [{"path": note.relative_to(self.root).as_posix(), "line": note_line + 1,
                  "quote": "2024-03-15 — перевели сервисы на новую схему."}]

        # 1. Project quarterly history archive (pure CommonMark)
        proj_path = storage.create(self.root, "project", "Флакон осень", direction=self.perfume_dir)
        proj_id = storage.read_record(proj_path)["id"]
        project_updates.write_update(
            self.root, proj_id, field="event", text="Утвердили состав осенней композиции.",
            date="2024-02-10", sources=src_p,
            revision=project_updates.read_updates(self.root, proj_id)["revision"],
        )
        preview_p = history_archive.rotate(self.root, proj_id, as_of=date(2026, 11, 29), min_kept=0)
        applied_p = history_archive.rotate(
            self.root, proj_id, as_of=date(2026, 11, 29), min_kept=0, apply=preview_p["revision"]
        )
        arc_p = self.root / applied_p["archives"][0]["path"]
        self._assert_no_html_comments(proj_path, arc_p)

        # 2. Direction monthly history archive (pure CommonMark)
        dir_path = storage.find_record(self.root, self.it_dir)
        project_updates.write_update(
            self.root, self.it_dir, field="event", text="Перевели сервисы на новую схему.",
            date="2024-03-15", sources=src_d,
            revision=project_updates.read_updates(self.root, self.it_dir)["revision"],
        )
        preview_d = history_archive.rotate(self.root, self.it_dir, as_of=date(2026, 11, 29), min_kept=0)
        applied_d = history_archive.rotate(
            self.root, self.it_dir, as_of=date(2026, 11, 29), min_kept=0, apply=preview_d["revision"]
        )
        arc_d = self.root / applied_d["archives"][0]["path"]
        self._assert_no_html_comments(dir_path, arc_d)

        # Both archives are searchable with history=True and clean in vault_check
        self.assertTrue(search.search(self.root, "осенней композиции", history=True))
        self.assertTrue(search.search(self.root, "новую схему", history=True))
        self.assertEqual(check_vault(self.root)["status"], "ok")

        # Tampering archive .md raises ConflictError
        saved_arc = arc_p.read_bytes()
        arc_p.write_text(arc_p.read_text(encoding="utf-8") + "\nПодмена.\n", encoding="utf-8")
        with self.assertRaises(storage.ConflictError):
            archive_reader.read_path(self.root, applied_p["archives"][0]["path"])
        arc_p.write_bytes(saved_arc)

        # Tampering Archive/State/history/<key>.json raises ConflictError
        arc_key = archive_reader.archive_state_key(applied_p["archives"][0]["path"])
        arc_state_file = state_store.archive_state_path(self.root, "history", arc_key)
        saved_arc_st = arc_state_file.read_bytes()
        tampered = json.loads(saved_arc_st.decode("utf-8"))
        tampered["origin"]["path"] = "Projects/Fake.md"
        arc_state_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(storage.ConflictError):
            archive_reader.read_path(self.root, applied_p["archives"][0]["path"])
        arc_state_file.write_bytes(saved_arc_st)
        self.assertEqual(archive_reader.read_path(self.root, applied_p["archives"][0]["path"])["owner_id"], proj_id)

        # Legacy archive with <!-- brain-history-archive: --> and <!-- brain-history-origin: --> still reads cleanly
        legacy_proj = storage.create(self.root, "project", "Старый архив", direction=self.personal_dir)
        lp_rec = storage.read_record(legacy_proj)
        lp_id = lp_rec["id"]
        lp_rev = lp_rec["revision"]
        leg_rel = f"Archive/ProjectHistory/{archive_reader.owner_folder(lp_id)}/2023-Q1-{lp_rev}.md"
        leg_path = self.root / leg_rel
        leg_path.parent.mkdir(parents=True, exist_ok=True)
        entry_line = "- 2023-02-01 — Историческое событие.\n"
        leg_origin = {
            "id": lp_id,
            "path": legacy_proj.relative_to(self.root).as_posix(),
            "revision": lp_rev,
            "ranges": [{
                "section": "Журнал",
                "start": 10,
                "end": 10,
                "archiveStart": 6,
                "sha256": hashlib.sha256(entry_line.encode("utf-8")).hexdigest(),
            }],
            "originalLines": {},
        }
        leg_content = (
            f"{archive_reader.ORIGIN}{storage.comment_json(leg_origin)} -->\n"
            f"# Старый архив · 2023-Q1\n\n## Журнал\n\n{entry_line}"
        ).encode("utf-8")
        leg_path.write_bytes(leg_content)
        leg_pointer = {
            "path": leg_rel,
            "sha256": hashlib.sha256(leg_content).hexdigest(),
            "plan": "b" * 64,
            "entries": 1,
            "parts": 1,
        }
        legacy_proj.write_text(
            legacy_proj.read_text(encoding="utf-8")
            + f"\n## Архив истории\n\n[2023-Q1](../{leg_rel})\n"
            + f"{archive_reader.POINTER}{storage.comment_json(leg_pointer)} -->\n",
            encoding="utf-8",
        )
        loaded_leg = archive_reader.read_path(self.root, leg_rel)
        self.assertEqual(loaded_leg["owner_id"], lp_id)
        self.assertEqual(archive_reader.visible_lines(loaded_leg)[6], entry_line.strip())
        self.assertEqual(check_vault(self.root)["status"], "ok")


if __name__ == "__main__":
    unittest.main()
