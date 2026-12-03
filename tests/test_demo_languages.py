from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import threading
import unittest
from zipfile import ZipFile

from second_brain import demo_cleanup, storage
from second_brain.demo import DemoVault
from second_brain.examples import create_examples
from second_brain.webserver import server


class DemoLanguageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def verify_citation(self, root, source, answer=None):
        lines = (root / source["path"]).read_text(encoding="utf-8").splitlines()
        for row in source["lines"]:
            self.assertEqual(lines[row["n"] - 1], row["text"])
        if answer:
            self.assertEqual(lines[source["start"] - 1], answer)

    def user_files(self, root):
        return {file: file.read_bytes() for glob in ("*.md", "Settings/**/*")
                for file in root.rglob(glob) if file.is_file()}

    def test_both_demo_languages_cite_live_sources_without_modifying_owner_records(self):
        for initial in ("ru", "en"):
            root = self.root / initial
            create_examples(root, language=initial)
            demo = DemoVault(root)
            record = demo.add_direction({"title": "Лаборатория", "noteTitle": "My notebook",
                                         "body": "The blue sample is called Лазурь.", "requestId": "my-example"})
            original = self.user_files(root)
            self.assertEqual(len([r for _, r in storage.iter_records(root) if r["type"] == "direction"]), 4)
            for language in ("en", "ru", "en"):
                with self.subTest(initial=initial, language=language):
                    guide = demo.guide(language)
                    self.assertEqual(guide["custom"], [record])
                    self.assertEqual([len(s["questions"]) for s in guide["scenarios"]], [2, 1, 2])
                    self.assertEqual(guide["scenarios"][1]["title"], "Personal life" if language == "en" else "Личное")
                    for scenario in guide["scenarios"]:
                        for q in scenario["questions"]:
                            answer = demo.ask({"questionId": q["id"]}, language)
                            if language == "en":
                                # The same question typed into ordinary search must
                                # find the same evidence as the lesson button.
                                results = demo.ask({"query": q["text"]}, language)["items"]
                                self.assertEqual([r["answer"] for r in results],
                                                 [answer["answer"]] if answer["supported"] else [])
                            self.assertNotIn("sourceLanguage", q)
                            if q["id"] == "3-2":
                                self.assertFalse(answer["supported"])
                                self.assertIn("one day" if language == "en" else "сутки", answer["answer"])
                                self.verify_citation(root, answer["source"])
                            else:
                                self.assertTrue(answer["supported"])
                                self.verify_citation(root, answer["source"], answer["answer"])
                            if q["id"] == "2-1" and language == "en":
                                self.assertEqual((answer["source"]["path"], answer["source"]["start"],
                                                  answer["answer"]), ("Notes/Travel checklist.md", 9,
                                                                      "The spare key is in the blue pouch."))
                    group = demo.ask({"query": guide["suggestedQuery"]}, language)
                    self.assertEqual(len(group["items"]), 2)
                    for item in group["items"]:
                        self.verify_citation(root, item["source"], item["answer"])
                    own = demo.ask({"noteId": record["notes"][0]["id"], "query": "blue sample"}, language)
                    self.verify_citation(root, own["source"], "The blue sample is called Лазурь.")
                    self.assertEqual(self.user_files(root), original)

    def test_old_russian_demo_opens_in_english_without_claiming_unrelated_english_notes(self):
        root = self.root / "old"
        create_examples(root, bilingual=False)
        (root / ".second-brain-demo/seed.json").unlink()  # First-generation examples.
        personal = storage.read_record(root / "Directions/Личное.md")["id"]
        owner_note = storage.create(root, "note", "Travel checklist", "My spare key is in the shed.", direction=personal)
        demo = DemoVault(root)
        stored = self.user_files(root)
        guide = demo.guide("en")
        question, = guide["scenarios"][1]["questions"]
        self.assertEqual(question["text"], "Where is the spare key from the travel kit?")
        self.assertEqual(question["sourceLanguage"], "ru")
        reply = demo.ask({"questionId": question["id"]}, "en")
        self.assertEqual(reply["source"]["path"], "Notes/Памятка для поездок.md")
        self.verify_citation(root, reply["source"], "Запасной ключ хранится в синем чехле.")
        self.assertEqual(len(demo.ask({"query": guide["suggestedQuery"]}, "en")["items"]), 2)
        self.assertEqual(self.user_files(root), stored)
        plan = demo_cleanup.preview(root)
        demo_cleanup.apply(root, plan["revision"])
        self.assertEqual(owner_note.read_bytes(), stored[owner_note])

    def test_edited_english_examples_and_owner_files_survive_cleanup(self):
        root = self.root / "new"
        create_examples(root, "en")
        demo = DemoVault(root)
        path = root / "Notes/Cedar trial.md"
        cedar = storage.read_record(path)
        planned = cedar["body"] + "\nAfter one day, we should check again."
        storage.update(root, cedar["id"], planned, cedar["revision"])
        self.assertFalse(demo.ask({"questionId": "3-2"}, "en")["supported"])
        measured = "After one day, only a trace of cedar remained."
        storage.update(root, cedar["id"], planned + "\n" + measured, storage.read_record(path)["revision"])
        result = demo.ask({"questionId": "3-2"}, "en")
        self.assertTrue(result["supported"])
        self.verify_citation(root, result["source"], measured)
        owner = storage.create(root, "note", "Мои наблюдения", "I prefer sandalwood.")
        saved = {p: p.read_bytes() for p in (owner, path, root / storage.LANGUAGE_FILE, root / "Start-Here.md")}
        plan = demo_cleanup.preview(root)
        applied = demo_cleanup.apply(root, plan["revision"])
        self.assertEqual({p: p.read_bytes() for p in saved}, saved)
        self.assertEqual((root / "Home.md").read_text(), storage.ENGLISH_START_PAGES["Home.md"])
        with ZipFile(root / applied["archive"]) as archive:
            self.assertIn("Notes/Travel checklist.md", archive.namelist())
            self.assertIn("Notes/Памятка для поездок.md", archive.namelist())
            self.assertNotIn("Notes/Cedar trial.md", archive.namelist())

    def test_recover_seed_catalog_after_a_source_was_renamed(self):
        root = self.root / "recover"
        create_examples(root, "en")
        source = root / "Notes/Travel checklist.md"
        record = storage.read_record(source)
        moved = source.rename(source.with_name("Owner shelf.md"))
        storage.create(root, "note", "Travel checklist", "The spare key is at the office.", direction=record["direction"])
        personal = root / "Directions/Personal life.md"
        personal.rename(personal.with_name("Home and travel.md"))
        replacement = storage.create(root, "direction", "Личное", "My personal rules.")
        (root / "Settings/Demo/catalog.json").unlink()
        reopened = DemoVault(root)
        self.assertIn(storage.read_record(replacement)["id"], {r["id"] for r in reopened.guide("en")["custom"]})
        self.assertEqual(reopened.catalog["directions"]["Личное"], record["direction"])
        result = reopened.ask({"questionId": "2-1"}, "en")
        self.assertEqual(root / result["source"]["path"], moved)
        self.verify_citation(root, result["source"], "The spare key is in the blue pouch.")

    def test_browser_switch_preserves_open_citation_progress_and_draft(self):
        chrome = (shutil.which("chromium") or shutil.which("google-chrome")
                  or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        node = shutil.which("node")
        if not node or not Path(chrome).is_file():
            self.skipTest("Chromium and Node.js are required for browser interaction.")
        root = self.root / "browser-vault"
        DemoVault(root, language="en")
        profile = self.root / "chrome"
        args = [chrome, "--headless", "--no-sandbox", "--disable-gpu", "--no-first-run",
                "--user-data-dir=" + str(profile), "--remote-debugging-port=0", "about:blank"]
        with server(root, 0) as httpd:
            worker = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
            worker.start()
            try:
                with subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as browser:
                    try:
                        script = Path(__file__).parent / "browser" / "demo-language.mjs"
                        result = subprocess.run([node, str(script), str(profile / "DevToolsActivePort"),
                                                 f"http://127.0.0.1:{httpd.server_port}/"],
                                                capture_output=True, text=True, timeout=40)
                        if result.returncode == 77:
                            self.skipTest("Node.js with WebSocket support is required.")
                        self.assertEqual(result.returncode, 0, result.stderr)
                    finally:
                        if browser.poll() is None:
                            browser.terminate()
                        try:
                            browser.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            browser.kill()
            finally:
                httpd.shutdown()
                worker.join()
        notes = [r for _, r in storage.iter_records(root) if r["title"] == "Seedlings"]
        self.assertEqual([r["body"].strip() for r in notes], ["Листья пахнут мятой."])
