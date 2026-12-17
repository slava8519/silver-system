"""Series folders must preserve report identity, evidence and local navigation."""
from __future__ import annotations

import json
from pathlib import Path
import re
from urllib.parse import unquote
from unittest.mock import patch

from second_brain.core import state_store, storage
from second_brain.reports import api as reports
from second_brain.vault import api as vault

if __package__:
    from .reports_fixture import ReportsFixture
else:
    from reports_fixture import ReportsFixture


class ReportCollections(ReportsFixture):
    def setUp(self) -> None:
        super().setUp()
        self.collections = self.archive / "Collections"
        self.proofs = []
        for title, fact in (("ИТ-проекты", "Стенд готов."), ("Личное", "Билеты куплены."),
                            ("Парфюмерия", "Проба выдержана.")):
            direction = storage.read_record(storage.create(self.root, "direction", title))
            note = storage.create(self.root, "note", "Итоги " + title, fact, direction=direction["id"])
            self.proofs.append({"path": note.relative_to(self.root).as_posix(),
                                "line": storage.read_record(note)["body_start"], "quote": fact})

    def _set_collection(self, series: dict, name: str) -> None:
        path = self.root / series["path"]
        path.write_text(path.read_text().replace("\n---\n", f"\ncollection: {json.dumps(name)}\n---\n", 1))

    def _check_links(self, issue: dict, depth: int) -> None:
        path = self.root / issue["path"]
        targets = [unquote(url) for url in re.findall(r"\]\(([^)]+)\)", path.read_text())]
        template = reports.get_template(self.root, issue["templateId"], issue["templateVersion"])
        expected = [template["path"], *(source["path"] for source in issue["sources"])]
        self.assertEqual(targets, ["../" * depth + target for target in expected])
        for url in targets:
            self.assertTrue((path.parent / url).is_file())

    def test_same_template_independent_series_and_one_off(self) -> None:
        once = self.issue(title="Итоги", sources=[self.proofs[0]])
        self.assertEqual(once["path"], "Reports/Итоги.md")
        self._check_links(once, 1)
        for index, proof in enumerate(self.proofs):
            with self.subTest(source=proof["path"]):
                series = self.series(request_id=f"series-{index}", title=f"Серия {index}", template_id="free-report")
                folder = self.collections / ("Series-" + series["id"])
                self.assertEqual(series["collection"], folder.name)
                first = self.period(series, "2026-11-02", "2026-11-08", title="Итоги", sources=[proof])
                self.assertEqual(self.root / first["path"], folder / "Итоги.md")
                self._check_links(first, 3)
                second = self.period(series, "2026-11-09", "2026-11-15", title="Итоги", sources=[proof])
                self.assertNotEqual(second["path"], first["path"])
                self.assertEqual((self.root / second["path"]).parent, folder)
                again = self.period(series, "2026-11-02", "2026-11-08", title="Итоги", sources=[proof])
                self.assertTrue(again["replayed"])
                self.assertEqual(again["revision"], first["revision"])
                self.assertEqual(again["path"], first["path"])
                listed = reports.list_issues(self.root, series_id=series["id"])
                self.assertNotIn("warnings", listed)
                self.assertEqual([item["id"] for item in listed["items"]], [second["id"], first["id"]])
                self.assertEqual(reports.get_series(self.root, series["id"])["nextStart"], "2026-11-16")
        self.assertEqual(len(list(self.collections.iterdir())), 3)
        self.assertEqual(reports.list_issues(self.root)["total"], 7)
        self.assertEqual(vault.check_vault(self.root, links=True)["status"], "ok")
        self.assertEqual(vault.check_vault(self.root)["status"], "ok")

    def test_series_validates_request_without_allocating_a_one_off_id(self) -> None:
        series = self.series()
        with patch("second_brain.reports.report_writes.request_identity", side_effect=AssertionError):
            period = (series, "2026-11-02", "2026-11-08")
            with self.unchanged(), self.assertRaises(ValueError):
                self.period(*period, request_id=" ")
            first = self.period(*period, request_id=None)
            again = self.period(*period, request_id="review")
            self.assertEqual(first["id"], again["id"])
            self.assertTrue(again["replayed"])

    def test_named_folder_source_edit_and_tamper_detection(self) -> None:
        series = self.series()
        self._set_collection(series, "QA-Radio")
        self.assertEqual(reports.get_series(self.root, series["id"])["collection"], "QA-Radio")
        draft = self.period(series, "2026-11-02", "2026-11-08", draft=True, sources=self.proofs[:2])
        path = self.root / draft["path"]
        self.assertEqual(path.parent, self.collections / "QA-Radio")
        self._check_links(draft, 3)
        keep = {"keep": draft["sources"][0]["keep"]}
        result = reports.edit_issue(self.root, draft["id"], body=draft["body"], revision=draft["revision"],
                                    sources=[self.proofs[2], keep])
        edited = reports.get_issue(self.root, draft["id"])
        self.assertEqual((edited["revision"], edited["path"]), (result["revision"], draft["path"]))
        self.assertNotIn("evidenceWarning", edited)
        self.assertEqual([s["quote"] for s in edited["sources"]], [self.proofs[i]["quote"] for i in (2, 0)])
        self._check_links(edited, 3)
        self.assertTrue(reports.read_issue_source(self.root, draft["id"], 0)["available"])
        self.assertEqual(vault.check_vault(self.root)["status"], "ok")
        clean = path.read_bytes()
        state = state_store.state_path(self.root, "report_issue", draft["id"])
        saved = state.read_bytes()
        path.write_bytes(clean.replace(b"](../../../Notes/", b"](../Notes/", 1))
        damaged = reports.get_issue(self.root, draft["id"])
        self.assertIn("evidenceWarning", damaged)
        self.assertGreater(vault.check_vault(self.root)["issues"]["total"], 0)
        with self.unchanged(), self.assertRaises(storage.ConflictError):
            reports.edit_issue(self.root, draft["id"], body="Правка", revision=damaged["revision"], sources=[])
        self.assertEqual(state.read_bytes(), saved)
        path.write_bytes(clean)
        reports.finalize_issue(self.root, draft["id"], revision=edited["revision"])
        self.assertEqual(reports.get_issue(self.root, draft["id"])["editorialStatus"], "final")

    def test_existing_flat_issue_replays_in_place_after_collection_is_set(self) -> None:
        series = self.series()
        issue = self.period(series, "2026-11-02", "2026-11-08", draft=True, sources=self.proofs[:1])
        nested = self.root / issue["path"]
        flat = nested.rename(self.archive / nested.name)
        flat.write_bytes(flat.read_bytes().replace(b"](../../../", b"](../"))
        self._set_collection(series, "Agendas")
        replay = self.period(series, "2026-11-02", "2026-11-08", draft=True, sources=self.proofs[:1])
        self.assertTrue(replay["replayed"])
        self.assertEqual(self.root / replay["path"], flat)
        self.assertNotIn("evidenceWarning", replay)
        self._check_links(replay, 1)
        new = self.period(series, "2026-11-09", "2026-11-15", sources=self.proofs[1:])
        self.assertEqual(Path(new["path"]).parent, Path("Reports/Collections/Agendas"))
        self._check_links(new, 3)
        self.assertEqual(reports.list_issues(self.root, series_id=series["id"])["total"], 2)

    def test_two_series_cannot_share_a_folder_even_with_different_case(self) -> None:
        first = self.series()
        second = self.series(request_id="other", title="Другой выпуск")
        self._set_collection(first, "QA-Radio")
        self._set_collection(second, "qa-radio")
        with self.unchanged(), self.assertRaises(storage.ConflictError):
            self.period(second, "2026-11-02", "2026-11-08")
        self.assertEqual(reports.list_issues(self.root)["total"], 0)

    def test_duplicate_series_id_isolated_but_both_folders_remain_reserved(self) -> None:
        broken = self.series()
        good = self.series(request_id="good", title="Исправная серия")
        source = self.root / broken["path"]
        copy = source.with_name("Duplicate.md")
        copy.write_bytes(source.read_bytes())
        self._set_collection(broken, "Reserved")
        page = reports.list_series(self.root)
        self.assertEqual([row["id"] for row in page["items"]], [good["id"]])
        paths = sorted([broken["path"], copy.relative_to(self.root).as_posix()])
        self.assertEqual(page["conflicts"], [{"id": broken["id"], "paths": paths}])
        self.assertEqual(reports.get_series(self.root, good["id"])["id"], good["id"])
        self.assertEqual(self.series(request_id="good", title="Исправная серия"), good)
        self.period(good, "2026-11-02", "2026-11-08")
        with self.unchanged():
            with self.assertRaises(storage.ConflictError):
                reports.get_series(self.root, broken["id"])
            with self.assertRaises(storage.ConflictError):
                self.series()
            with self.assertRaises(storage.ConflictError):
                self.period(broken, "2026-11-02", "2026-11-08")
        for index, name in enumerate(("Reserved", broken["collection"])):
            other = self.series(request_id=f"new-{index}", title=f"Ещё серия {index}")
            self._set_collection(other, name)
            with self.unchanged(), self.assertRaises(storage.ConflictError):
                self.period(other, "2026-11-02", "2026-11-08")

    def test_collection_name_cannot_select_another_path(self) -> None:
        series = self.series()
        card = self.root / series["path"]
        original = card.read_bytes()
        for name in ("../outside", "A/B", r"A\B", "..", str(self.root.parent / "outside"), "NUL", "weeklyreviews"):
            with self.subTest(name=name):
                card.write_bytes(original)
                self._set_collection(series, name)
                with self.unchanged(), self.assertRaises(ValueError):
                    self.period(series, "2026-11-02", "2026-11-08", sources=self.proofs[:1])
        self.assertFalse((self.root.parent / "outside").exists())
        self.assertEqual(reports.list_issues(self.root)["total"], 0)

    def test_malformed_folder_does_not_redirect_or_block_other_series(self) -> None:
        bad = self.series()
        good = self.series(request_id="other", title="Другой выпуск")
        path = self.root / bad["path"]
        path.write_text(path.read_text().replace("\n---\n", "\ncollection: [Other]\n---\n", 1))
        with self.unchanged(), self.assertRaises(ValueError):
            self.period(bad, "2026-11-02", "2026-11-08")
        self.assertEqual(reports.list_series(self.root)["warningCount"], 1)
        issue = self.period(good, "2026-11-02", "2026-11-08")
        self.assertEqual(Path(issue["path"]).parent.name, good["collection"])

    def test_collection_directory_cannot_be_a_symlink(self) -> None:
        series = self.series()
        self._set_collection(series, "Agendas")
        outside = self.root.parent / "outside"
        outside.mkdir()
        for path in (self.collections, self.collections / "Agendas"):
            with self.subTest(path=path):
                path.parent.mkdir(exist_ok=True)
                path.symlink_to(outside, target_is_directory=True)
                try:
                    with self.unchanged(), self.assertRaises(ValueError):
                        self.period(series, "2026-11-02", "2026-11-08", sources=self.proofs[:1])
                    self.assertEqual(list(outside.iterdir()), [])
                finally:
                    path.unlink()
