import json
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import storage
from second_brain.__main__ import command_line, run
from second_brain.people.api import People


class PeopleTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = storage.initialize(Path(self.temp.name) / "Notebook")
        self.people = People(self.root)
        self.studio = storage.read_record(storage.create(self.root, "direction", "Мастерская"))["id"]
        self.garden = storage.read_record(storage.create(self.root, "direction", "Сад"))["id"]
        self.source = {"id": "a" * 64, "path": "Sources/Originals/" + "a" * 64 + ".md"}
        (self.root / self.source["path"]).write_text("Куратор витрин\nВедёт обмен семенами\nНужна тихая комната\n")
        self.facts = [
            {"kind": "role", "direction": self.studio, "visibility": "shared", "line": 1, "text": "Куратор витрин"},
            {"kind": "role", "direction": self.garden, "visibility": "shared", "line": 2, "text": "Ведёт обмен семенами"},
            {"kind": "observation", "direction": self.garden, "visibility": "personal", "line": 3,
             "text": "Нужна тихая комната"},
        ]
        self.identity = {"name": "Рен Вера", "aliases": ["Рэн"], "new": True}
        with storage.write_lock(self.root):
            self.person = self.people.resolve(self.identity, self.source["id"])

    def apply(self, facts=None):
        with storage.write_lock(self.root):
            return self.people.apply(self.person, self.source, self.facts if facts is None else facts)

    def test_search_keeps_other_cards_and_recovers_person_after_markdown_repair(self):
        self.apply()
        line = "Запасной термометр лежит в зелёном ящике."
        storage.create(self.root, "note", "Мастерская зимой", body=line, direction=self.studio)
        path = self.root / self.person["path"]
        original = path.read_text()
        parser = command_line()

        def find(term):
            errors = StringIO()
            with redirect_stderr(errors):
                hits = run(parser.parse_args(["--vault", str(self.root), "search", term]))
            return hits, errors.getvalue()

        self.assertEqual(find("куратор")[0][0]["path"], self.person["path"])
        path.write_text(original.replace("> Куратор витрин", "", 1))
        for attempt in range(2):  # First sync drops old postings, second reads the warm index.
            with self.subTest(attempt=attempt):
                hits, warning = find("термометр")
                self.assertEqual(hits[0]["text"], line)
                self.assertIn(self.person["path"], warning)
                self.assertEqual(find("куратор")[0], [])
        from second_brain.search import api as search
        all_warnings, scoped_warnings = [], []
        hits = search.unified_search(self.root, "запасной термометр", warnings=all_warnings)
        self.assertEqual(hits[0]["text"], line)
        self.assertTrue(any(self.person["path"] in w for w in all_warnings))
        scoped = search.unified_search(self.root, "запасной термометр", direction=self.studio, warnings=scoped_warnings)
        self.assertNotIn(self.person["path"], str(scoped))
        self.assertEqual(scoped_warnings, [])
        cli = run(parser.parse_args(["--vault", str(self.root), "search", "запасной термометр", "--brief"]))
        self.assertTrue(any(self.person["path"] in w for w in cli["warnings"]))
        self.assertEqual(cli["items"][0]["text"], line)
        path.write_text(original)
        hits, warning = find("куратор")
        self.assertEqual((hits[0]["path"], warning), (self.person["path"], ""))
        self.assertEqual(find("тихая комната")[0], [])

    def test_shared_fields_and_candidates_never_project_a_personal_observation(self):
        self.apply()
        public = self.people.detail(self.person["id"])
        private = self.people.detail(self.person["id"], personal=True)
        self.assertEqual([f["kind"] for f in public["facts"]], ["role", "role"])
        self.assertEqual([f["text"] for f in private["facts"]], [x["text"] for x in self.facts])
        self.assertNotIn("тихая комната", json.dumps(public, ensure_ascii=False))
        found = list(self.people.shared_facts([self.garden]))
        self.assertEqual([f["text"] for f in found], ["Ведёт обмен семенами"])
        self.assertEqual(found[0]["personId"], self.person["id"])
        self.assertEqual(found[0]["aliases"], ["Рэн"])
        self.assertEqual(self.people.candidates("рэн", direction_id=self.garden), [self.person])
        for f in found:
            self.assertEqual((self.root / f["path"]).read_text().splitlines()[f["cardLine"] - 1], "> " + f["text"])
        private_fact = private["facts"][-1]
        change = {"id": self.person["id"], "factId": private_fact["id"], "revision": private["revision"],
                  "text": "Предпочитает тишину"}
        for implicit in [False, "true", 1]:
            with self.assertRaises(ValueError):
                self.people.correct({**change, "personal": implicit})
        self.people.correct({**change, "personal": True})
        self.assertNotIn("тишину", json.dumps(list(self.people.shared_facts()), ensure_ascii=False))

    def test_replay_manual_changes_correction_history_and_conflict(self):
        full = self.apply()
        path = self.root / self.person["path"]
        first_bytes = path.read_bytes()
        self.assertEqual(self.apply()["revision"], full["revision"])
        self.assertEqual(path.read_bytes(), first_bytes)
        role = full["facts"][0]
        text = path.read_text().replace("> Куратор витрин", "> Куратор экспозиции")
        path.write_text(text + "\nМоя заметка вне блока.\n")
        direct = self.people.detail(self.person["id"])
        observed = direct["facts"][0]
        self.assertEqual(observed["text"], "Куратор экспозиции")
        self.assertTrue(observed["editedInFile"])
        self.assertEqual(observed["history"], [{"action": "imported", "text": role["quote"]}])
        change = {"id": self.person["id"], "factId": role["id"], "revision": full["revision"], "text": "Куратор зала"}
        with self.assertRaises(storage.ConflictError):
            self.people.correct(change)
        reconciled = self.apply()
        self.assertEqual(reconciled["facts"][0]["text"], observed["text"])
        self.assertFalse(reconciled["facts"][0]["editedInFile"])
        self.assertEqual(self.apply()["revision"], reconciled["revision"])
        fixed = self.people.correct({**change, "revision": reconciled["revision"]})
        self.assertEqual(fixed["facts"][0]["history"], [
            {"action": "imported", "text": role["quote"]}, {"action": "observed", "text": observed["text"]}])
        self.assertEqual(fixed["facts"][0]["sourceId"], self.source["id"])
        self.assertEqual(fixed["facts"][0]["quote"], "Куратор витрин")
        self.assertIn("Моя заметка вне блока.", path.read_text())
        self.assertEqual(self.apply()["revision"], fixed["revision"])
        self.assertEqual(self.people.detail(self.person["id"])["facts"], fixed["facts"])

    def test_identity_is_explicit_reusable_and_survives_renames(self):
        with storage.write_lock(self.root):
            with self.assertRaises(ValueError):
                self.people.resolve({"name": self.identity["name"]}, self.source["id"])
            self.assertEqual(self.people.resolve(self.identity, self.source["id"]), self.person)
            other = self.people.resolve(self.identity, "b" * 64)
            self.assertNotEqual(other["id"], self.person["id"])
            self.assertEqual(self.people.resolve({"id": self.person["id"]}, "b" * 64), self.person)
        self.assertEqual({c["id"] for c in self.people.candidates("рэн")}, {other["id"], self.person["id"]})
        moved = self.root / "People" / "Renamed.md"
        (self.root / self.person["path"]).rename(moved)
        moved.write_text(moved.read_text().replace('title: "Рен Вера"', 'title: "Вера Р."'))
        with storage.write_lock(self.root):
            again = self.people.resolve(self.identity, self.source["id"])
        self.assertEqual((again["id"], again["name"], again["path"]), (self.person["id"], "Вера Р.", "People/Renamed.md"))
        (moved.parent / ".hidden.md").write_text("Private")
        self.assertEqual(set(self.people.paths()), {moved, self.root / other["path"]})
        (moved.parent / "Index.md").write_text("# Мои контакты")
        self.assertEqual(set(self.people.card_paths()), {moved, self.root / other["path"]})
        self.assertEqual(self.people.candidates(limit=1, offset=1), self.people.candidates()[1:2])
        self.assertEqual(self.people.candidates(direction_id=self.studio), [])
        self.apply([self.facts[-1]])
        self.assertEqual(self.people.candidates(direction_id=self.garden), [])

    def test_changed_visibility_and_duplicate_ids_fail_closed(self):
        full = self.apply()
        with self.assertRaises(storage.ConflictError):
            self.apply([{**self.facts[0], "visibility": "personal"}])
        self.assertEqual(self.people.detail(self.person["id"])["revision"], full["revision"])
        path = self.root / self.person["path"]
        data = path.read_text()
        self.assertNotIn("<!--", data)
        from second_brain.core import state_store
        state_path = state_store.state_path(self.root, "person", self.person["id"])
        state_data = state_path.read_text()
        state_path.write_text(state_data.replace('"visibility": "personal"', '"visibility": "typo"'))
        with self.assertRaises(ValueError):
            list(self.people.shared_facts())
        state_path.write_text(state_data)
        (path.parent / "Copy.md").write_text(data)
        with self.assertRaises(ValueError):
            self.people.detail(self.person["id"])

    def test_apply_and_correct_on_legacy_brain_fact_card_preserve_all_facts(self):
        from second_brain.core import state_store
        from second_brain.people import api as people_mod

        path = self.root / self.person["path"]
        _, hdr = storage.parse_record(path, path.read_bytes(), kinds={"person"})
        legacy_fact = self.facts[0]
        legacy_id = people_mod.fact_id(self.person["id"], self.source["id"], legacy_fact)
        payload = {
            "id": legacy_id,
            "kind": legacy_fact["kind"],
            "direction": legacy_fact["direction"],
            "visibility": legacy_fact["visibility"],
            "sourceId": self.source["id"],
            "sourcePath": self.source["path"],
            "line": legacy_fact["line"],
            "quote": legacy_fact["text"],
        }
        path.write_bytes(hdr + (
            f"\n# {self.person['name']}\n\n## Общие факты\n\n"
            f"### Роль · Мастерская · общее\n"
            + people_mod.format_marker(people_mod.FACT_MARKER, payload)
            + f"\n> {legacy_fact['text']}\n"
        ).encode("utf-8"))

        with storage.write_lock(self.root):
            applied = self.people.apply(self.person, self.source, [self.facts[1]])
        self.assertEqual(len(applied["facts"]), 2)
        self.assertEqual({f["text"] for f in applied["facts"]}, {self.facts[0]["text"], self.facts[1]["text"]})
        self.assertEqual(path.read_text(encoding="utf-8").count(people_mod.FACT_MARKER), 1)
        self.assertEqual(len(state_store.read_state(self.root, "person", self.person["id"])["facts"]), 1)

        new_fact = next(f for f in applied["facts"] if f["id"] != legacy_id)
        corrected = self.people.correct({
            "id": self.person["id"],
            "factId": new_fact["id"],
            "revision": applied["revision"],
            "text": "Координатор обмена семенами",
        })
        self.assertEqual(len(corrected["facts"]), 2)
        self.assertEqual(
            next(f for f in corrected["facts"] if f["id"] == new_fact["id"])["text"],
            "Координатор обмена семенами",
        )
        self.assertEqual(
            next(f for f in corrected["facts"] if f["id"] == legacy_id)["text"],
            legacy_fact["text"],
        )


if __name__ == "__main__":
    unittest.main()
