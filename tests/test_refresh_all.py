from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from examples.gantt_vault import generate
from second_brain import storage
from second_brain.gantt import Gantt
from second_brain.inbox.api import Inbox
from second_brain.planning import Planning
from second_brain.projects import api as project_updates
from second_brain.refresh import refresh_all
from second_brain.search import api as search


class RefreshAllTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "Practice"

    def cli(self, *arguments):
        output = subprocess.check_output(
            [sys.executable, "-m", "second_brain", "--vault", str(self.root), "refresh-all", *arguments],
            cwd=Path(__file__).resolve().parents[1], text=True)
        return json.loads(output)

    def markdown(self):
        return {p.relative_to(self.root): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.root.rglob("*.md")}

    def test_shared_tasks_are_read_once_when_refreshing_multiple_open_plans(self):
        storage.initialize(self.root)
        planning = Planning(self.root)
        area = storage.read_record(storage.create(self.root, "direction", "Мастерская"))
        project = storage.read_record(storage.create(self.root, "project", "Поставка", direction=area["id"]))
        tasks = [planning.create_task(f"Работа {i}", project=project["id"]) for i in range(20)]
        for i in range(10):
            plan = planning.create_plan(f"План {i}")
            planning.add_task(plan["id"], tasks[i]["id"])
            planning.add_task(plan["id"], tasks[-1]["id"])
        search.rebuild(self.root)
        reads = Counter()
        read_bytes = Path.read_bytes

        def counted(path):
            if path.parent == self.root / "Tasks" and path.suffix == ".md":
                reads[path] += 1
            return read_bytes(path)

        with patch.object(Path, "read_bytes", counted):
            result = refresh_all(self.root)
        self.assertEqual(result["issues"]["items"], [])
        self.assertEqual(result["changedCards"], 0)
        self.assertEqual(reads, Counter({self.root / task["path"]: 1 for task in tasks}))

    def test_one_command_updates_three_directions_and_retries_without_writes(self):
        generate(self.root, with_project_updates=True)
        directions = [record for _, record in storage.iter_records(self.root) if record["type"] == "direction"]
        projects = []
        for area in directions:
            path = storage.create(self.root, "project", "Проба " + area["title"],
                                  body="Решили провести сверку.\n", direction=area["id"])
            projects.append(storage.read_record(path)["id"])
        task = Planning(self.root).create_task("Сверить один экземпляр")
        statement = "2026-11-26. Экземпляр сверили с оригиналом."
        note = storage.create(self.root, "note", "Результат сверки", body=statement)
        source = {"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"],
                  "quote": statement}
        Gantt(self.root).edit({"id": task["id"], "revision": task["revision"], "actor": "ai", "field": "latest",
                               "text": "Экземпляр проверен.", "date": "2026-11-26", "sources": [source]})
        inbox = Inbox(self.root)
        original = "Ведёт проверку."
        (self.root / "Inbox" / "Роли.md").write_text(original)
        receipt = inbox.process({"path": "Inbox/Роли.md", "revision": inbox.preview("Inbox/Роли.md")["revision"],
                                 "person": {"new": True, "name": "Рита"},
                                 "facts": [{"line": 1, "text": original, "visibility": "shared", "kind": "role",
                                            "direction": directions[0]["id"]}]})
        person = self.root / receipt["person"]["path"]
        person.write_text(person.read_text().replace("> " + original, "> Ведёт финальную проверку."))
        pending = self.root / "Inbox" / "Ещё не разобрано.md"
        pending.write_text("Утвердили другой вариант.")
        before = self.markdown()
        first = self.cli("--limit", "1")
        after = self.markdown()
        changed = [path for path in before if before[path] != after[path]]
        self.assertEqual(first["issues"]["items"], [])
        # Person observed-edit history is written to Settings/State/people/ without dirtying People/*.md.
        self.assertEqual(first["changedCards"], len(changed) + first["personHistoryAdded"])
        self.assertGreaterEqual(first["eventsAdded"], 3)
        self.assertGreaterEqual(first["summariesUpdated"], 3)
        self.assertEqual(first["cards"]["direction"], 3)
        self.assertEqual(first["cards"]["task"], 12)
        self.assertEqual(first["cards"]["plan"], 4)
        self.assertEqual(first["personHistoryAdded"], 1)
        self.assertEqual(Gantt(self.root).detail(task["id"])["brief"]["text"], "Экземпляр проверен.")
        self.assertEqual(set(before), set(after))
        self.assertEqual({path.parts[0] for path in changed}, {"Projects", "Tasks"})
        for project in projects:
            state = project_updates.read_updates(self.root, project)
            self.assertEqual(state["total"], 1)
            self.assertTrue(state["events"][0]["sources"][0]["available"])
            self.assertEqual(state["brief"]["text"], state["events"][0]["text"])
            self.assertTrue(search.search(self.root, "сверку", record_id=project))
        again = self.cli()
        self.assertEqual([again[name] for name in ("changedCards", "eventsAdded", "summariesUpdated", "personHistoryAdded")],
                         [0, 0, 0, 0])
        self.assertFalse(again["indexRebuilt"])
        self.assertEqual(self.markdown(), after)

    def test_empty_vault_and_index_failure_return_a_bounded_report(self):
        storage.initialize(self.root)
        empty = refresh_all(self.root)
        self.assertEqual((empty["totalCards"], empty["changedCards"], empty["issues"]["total"]), (0, 0, 0))
        path = storage.create(self.root, "note", "Повреждённая запись")
        path.write_text(path.read_text().replace("schema_version: 1", "schema_version: 7"))
        damaged = self.cli("--limit", "1")
        self.assertFalse(damaged["indexRebuilt"])
        self.assertEqual(damaged["issues"]["total"], 2)
        self.assertTrue(damaged["issues"]["truncated"])
        self.assertEqual(damaged["issues"]["items"][0]["path"], path.relative_to(self.root).as_posix())
        next_page = self.cli("--limit", "1", "--offset", "1")
        self.assertEqual(next_page["issues"]["items"][0]["path"], ".second-brain/search.sqlite3")
