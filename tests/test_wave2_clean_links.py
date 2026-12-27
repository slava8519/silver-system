"""Wave 2 tests: 2-pass entry_matcher (§3.1) and pure-CommonMark Group B link sections."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from second_brain.core import entry_matcher, state_store, storage
from second_brain.vault import api as vault_check
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Dependencies, Planning
from second_brain.projects.api import ProjectMembership
from second_brain.people.api import Teams


class EntryMatcherTests(unittest.TestCase):
    def test_pass1_exact_pass2_unique_key_and_ambiguous_prose_unmerged(self):
        e1_text = "Перевели расчёты на новый сервис."
        e2_text = "Проверили первый прототип флакона."
        e3_text = "Согласовали бюджет закупки флаконов и крышек с поставщиком."
        e4_text = "Настроили стенд нагрузочного тестирования и графики метрик."
        e5_text = "Удалённый пункт, который больше не нужен."

        state_entries = [
            {
                "id": "e1",
                "field": "last",
                "date": "2026-12-01",
                "textDigest": entry_matcher.text_digest(e1_text),
                "textSnapshot": e1_text,
                "footerLinks": ["Sources/note1.md"],
                "sources": [{"path": "Sources/note1.md", "line": 3}],
                "manual": False,
            },
            {
                "id": "e2",
                "field": "last",
                "date": "2026-12-02",
                "textDigest": entry_matcher.text_digest(e2_text),
                "textSnapshot": e2_text,
                "footerLinks": ["Sources/note2.md"],
                "sources": [{"path": "Sources/note2.md", "line": 5}],
                "manual": False,
            },
            {
                "id": "e3",
                "field": "last",
                "date": "2026-12-03",
                "textDigest": entry_matcher.text_digest(e3_text),
                "textSnapshot": e3_text,
                "footerLinks": ["Sources/meeting.md"],
                "sources": [{"path": "Sources/meeting.md", "line": 10}],
                "manual": False,
            },
            {
                "id": "e4",
                "field": "last",
                "date": "2026-12-03",
                "textDigest": entry_matcher.text_digest(e4_text),
                "textSnapshot": e4_text,
                "footerLinks": ["Sources/meeting.md"],
                "sources": [{"path": "Sources/meeting.md", "line": 22}],
                "manual": False,
            },
            {
                "id": "e5",
                "field": "last",
                "date": "2026-12-04",
                "textDigest": entry_matcher.text_digest(e5_text),
                "textSnapshot": e5_text,
                "footerLinks": ["Sources/old.md"],
                "sources": [{"path": "Sources/old.md", "line": 1}],
                "manual": False,
            },
        ]

        visible = [
            {
                "field": "last", "date": "2026-12-01",
                "text": "Перевели расчёты на новый сервис.   ",  # trailing spaces normalized -> Pass 1
                "footerLinks": ["Sources/note1.md"],
            },
            {
                "field": "last", "date": "2026-12-02",
                "text": "Переписали вручную заметку о флаконе (совсем другой текст).",  # unique key -> Pass 2
                "footerLinks": ["Sources/note2.md"],
            },
            {
                "field": "last", "date": "2026-12-03",
                "text": "Настроили стенд нагрузочного тестирования и обновили графики метрик.",  # ambiguous links -> unmerged
                "footerLinks": ["Sources/meeting.md"],
            },
            {
                "field": "last", "date": "2026-12-03",
                "text": "Согласовали бюджет закупки флаконов и крышек с основным поставщиком.",  # ambiguous links -> unmerged
                "footerLinks": ["Sources/meeting.md"],
            },
            {
                "field": "last", "date": "2026-12-05",
                "text": "Новая ручная запись без состояния.",
                "footerLinks": [],
            },
        ]

        matches, disappeared, diagnostics = entry_matcher.match_visible_entries_with_diagnostics(visible, state_entries)
        by_idx = {idx: (sto["id"] if sto else None, manual) for idx, sto, manual in matches}
        self.assertEqual(by_idx[0], ("e1", False))
        self.assertEqual(by_idx[1], ("e2", True))
        self.assertEqual(by_idx[2], (None, False))
        self.assertEqual(by_idx[3], (None, False))
        self.assertEqual(by_idx[4], (None, False))
        self.assertEqual([e["id"] for e in disappeared], ["e3", "e4", "e5"])
        self.assertEqual(len(diagnostics), 1)
        self.assertEqual(diagnostics[0]["code"], "ambiguous_entry_match")
        self.assertEqual(diagnostics[0]["visibleIndices"], [2, 3])
        self.assertFalse(hasattr(entry_matcher, "jaccard"))
        self.assertFalse(hasattr(entry_matcher, "stems_of"))

    def test_ambiguous_shared_links_without_id_stay_separate_with_diagnostic(self):
        state_entries = [
            {
                "id": "a", "field": "last", "date": "2026-12-03",
                "textDigest": entry_matcher.text_digest("Альфа бета гамма"),
                "textSnapshot": "Альфа бета гамма",
                "footerLinks": ["Sources/s.md"],
            },
            {
                "id": "b", "field": "last", "date": "2026-12-03",
                "textDigest": entry_matcher.text_digest("Дельта эпсилон дзета"),
                "textSnapshot": "Дельта эпсилон дзета",
                "footerLinks": ["Sources/s.md"],
            },
        ]
        visible = [
            {
                "field": "last", "date": "2026-12-03",
                "text": "Совершенно несвязанный текст про другое",
                "footerLinks": ["Sources/s.md"],
            },
        ]
        matches, disappeared, diagnostics = entry_matcher.match_visible_entries_with_diagnostics(visible, state_entries)
        self.assertEqual(matches, [(0, None, False)])
        self.assertEqual(len(disappeared), 2)
        self.assertEqual(diagnostics[0]["code"], "ambiguous_entry_match")


class CleanCommonMarkLinksTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = storage.initialize(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_three_directions_group_b_writes_zero_html_comments_and_survives_deletions(self):
        it_dir = storage.read_record(storage.create(self.root, "direction", "ИТ-проекты"))["id"]
        personal_dir = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]
        perfume_dir = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]

        it_proj = storage.read_record(storage.create(self.root, "project", "Биллинг", direction=it_dir))["id"]
        perf_proj = storage.read_record(storage.create(self.root, "project", "Осенний аромат", direction=perfume_dir))["id"]

        planning = Planning(self.root)
        t_it = planning.create_task("Выкатить релиз", project=it_proj)
        t_pers = planning.create_task("Записаться к врачу", direction=personal_dir)
        t_perf = planning.create_task("Смешать формулу", project=perf_proj)

        plan = planning.create_plan("Декабрь 2026")
        plan = planning.add_task(plan["id"], t_it["id"])
        plan = planning.add_task(plan["id"], t_pers["id"])
        plan = planning.add_task(plan["id"], t_perf["id"])

        pm = ProjectMembership(self.root)
        pm.set(plan["id"], it_proj, present=True, revision=plan["revision"])
        pm.set(plan["id"], perf_proj, present=True, revision=planning.view(plan["id"])["revision"])

        okr = KeyResults(self.root)
        obj = okr.create_objective("Запустить релиз и аромат", plan_id=plan["id"], direction=it_dir)
        kr = okr.create("Ключевой результат", objective_id=obj["id"], unit="%", task_ids=[t_it["id"], t_perf["id"]])
        okr.context_project(kr["id"], perf_proj, present=True, revision=kr["revision"])

        deps = Dependencies(self.root)
        deps.link(t_perf["id"], t_it["id"])

        teams = Teams(self.root)
        alice = teams.create_person("Алиса", request_id="alice")
        bob = teams.create_person("Боб", request_id="bob")
        team = teams.create("Основная", request_id="core")
        team = teams.member(team["id"], alice["id"], present=True, revision=team["revision"])
        team = teams.member(team["id"], bob["id"], present=True, revision=team["revision"])
        teams.set_context(revision=teams.context()["revision"], owner=alice["id"], team=team["id"])

        # Assert ZERO HTML comments in every Group B Markdown file.
        for rel in (plan["path"], obj["path"], kr["path"], t_perf["path"], team["path"], "Settings/Owner.md"):
            content = (self.root / rel).read_text(encoding="utf-8")
            self.assertNotIn("<!--", content, f"Unexpected HTML comment in {rel}:\n{content}")

        self.assertEqual(vault_check.check_vault(self.root)["status"], "ok")

        # Verify state graphs exist and preserve missing-target resolution.
        self.assertEqual([m["id"] for m in state_store.read_state(self.root, "plan", plan["id"])["members"]],
                         [t_it["id"], t_pers["id"], t_perf["id"]])
        self.assertEqual([m["id"] for m in state_store.read_state(self.root, "key_result", kr["id"])["members"]],
                         [t_it["id"], t_perf["id"]])
        self.assertEqual([p["id"] for p in state_store.read_state(self.root, "task", t_perf["id"])["predecessors"]],
                         [t_it["id"]])
        self.assertEqual([m["id"] for m in state_store.read_state(self.root, "team", team["id"])["members"]],
                         [alice["id"], bob["id"]])
        owner_state = state_store.read_state(self.root, "owner", "profile")
        self.assertEqual((owner_state["owner"]["id"], owner_state["team"]["id"]), (alice["id"], team["id"]))

        # Delete t_it on disk -> plan, KR, and predecessor graph still identify its exact UUID as missing.
        (self.root / t_it["path"]).unlink()
        self.assertTrue(planning.view(plan["id"])["items"][0]["missing"])
        self.assertEqual(planning.view(plan["id"])["items"][0]["id"], t_it["id"])
        self.assertEqual(deps.links(t_perf["id"])["predecessors"][0]["id"], t_it["id"])
        self.assertTrue(deps.links(t_perf["id"])["predecessors"][0]["missing"])

    def test_legacy_comment_sections_read_and_upgrade_cleanly_on_write(self):
        it_dir = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        planning = Planning(self.root)
        t1 = planning.create_task("Старая задача", direction=it_dir)
        t2 = planning.create_task("Новая задача", direction=it_dir)
        plan = planning.create_plan("Легаси план")
        plan_path = self.root / plan["path"]
        # Inject legacy <!-- plan-members --> + <!-- task-id: ... --> format manually (no Settings/State/).
        legacy_link = storage.markdown_link(t1["title"], self.root / t1["path"], plan_path.parent)
        raw = plan_path.read_text(encoding="utf-8")
        legacy_body = raw.replace(
            "## Задачи\n",
            f"## Задачи\n\n<!-- plan-members -->\n- {legacy_link} <!-- task-id: {t1['id']} -->\n<!-- /plan-members -->\n",
        )
        plan_path.write_text(legacy_body, encoding="utf-8")

        # Legacy read works transparently without Settings/State/.
        view = planning.view(plan["id"])
        self.assertEqual([row["id"] for row in view["items"]], [t1["id"]])

        # Adding a second task cleanly upgrades the section to pure CommonMark with 0 comments.
        updated = planning.add_task(plan["id"], t2["id"], expected_revision=view["revision"])
        self.assertEqual([row["id"] for row in updated["items"]], [t1["id"], t2["id"]])
        self.assertNotIn("<!--", plan_path.read_text(encoding="utf-8"))
        self.assertEqual([m["id"] for m in state_store.read_state(self.root, "plan", plan["id"])["members"]],
                         [t1["id"], t2["id"]])


if __name__ == "__main__":
    unittest.main()
