import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import build_package, codex_vault


class CodexVaultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.bundle.cleanup)
        plugin = Path(cls.bundle.name).resolve()
        cls.helper = plugin / "scripts/codex_vault.py"
        cls.helper.parent.mkdir()
        shutil.copyfile(build_package.ROOT / "tools/codex_vault.py", cls.helper)
        cls.archive = plugin / "runtime/second-brain.zip"
        build_package.build_package(build_package.ROOT, cls.archive)

    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.base = Path(base.name).resolve()
        self.vault = self.base / "Мои заметки"
        self.profile = self.base / "codex-profile"
        profile = patch.dict(os.environ, CODEX_HOME=str(self.profile))
        profile.start()
        self.addCleanup(profile.stop)

    def run_helper(self, action, path=None, success=True):
        return self.run_cli(action, str(path or self.vault), success=success)

    def run_cli(self, *args, cwd=None, success=True):
        result = subprocess.run([sys.executable, "-I", "-B", str(self.helper), *args],
                                cwd=cwd or self.base, capture_output=True, text=True, timeout=30)
        output = json.loads(result.stdout)
        self.assertEqual(result.returncode == 0, success, (output, result.stderr))
        return output

    def snapshot(self):
        return {p.relative_to(self.vault): p.read_bytes() for p in self.vault.rglob("*") if p.is_file()}

    def test_selection_follows_successful_setup_and_open_project(self):
        with patch.object(Path, "cwd", return_value=self.base):
            self.run_helper("inspect")
            with self.assertRaisesRegex(ValueError, "Выберите"):
                codex_vault.selected_vault()
            self.run_helper("create")
            self.assertEqual(codex_vault.selected_vault(), self.vault)
            other = self.base / "Другое хранилище"
            self.run_helper("create", other)
            self.run_helper("inspect")
            self.run_helper("connect", self.base / "пропал", success=False)
            self.assertEqual(codex_vault.selected_vault(), other)
            self.run_helper("connect")
            self.assertEqual(codex_vault.selected_vault(), self.vault)
        with patch.object(Path, "cwd", return_value=other / "Notes"):
            self.assertEqual(codex_vault.selected_vault(), other)

    def test_selection_write_failure_still_reports_successful_installation(self):
        self.profile.write_text("existing file", encoding="utf-8")
        result = self.run_helper("create")
        self.assertEqual(result["state"], "installed")
        self.assertIn("selectionWarning", result)
        self.assertTrue((self.vault / "Home.md").is_file())

    def test_inspect_from_another_chat_uses_selected_vault_and_respects_explicit_path(self):
        self.assertIn("Выберите", self.run_cli("inspect", success=False)["error"])
        self.assertFalse(self.profile.exists())
        self.run_helper("create")
        selected = self.base / "Другое хранилище"
        self.run_helper("create", selected)
        for cwd, args, expected in (
            (self.base, (), selected),
            (self.vault / "Inbox", (), self.vault),
            (self.vault / "Inbox", (str(selected),), selected),
            (self.base, (str(self.vault),), self.vault),
            (self.base, (), selected),
        ):
            result = self.run_cli("inspect", *args, cwd=cwd)
            self.assertEqual(result["state"], "installed")
            self.assertEqual(result["vault"], str(expected))
            self.assertEqual(result["runtime"], str(expected / ".runtime"))
            self.assertEqual(result["filesChanged"], 0)

    def test_create_inspect_and_reconnect_without_updates_or_extra_files(self):
        self.assertEqual(self.run_helper("inspect")["state"], "missing")
        self.assertFalse(self.vault.exists())
        self.assertIn("create", self.run_helper("connect", success=False)["error"])
        result = self.run_helper("create")
        self.assertEqual(result["state"], "installed")
        self.assertEqual(result["vault"], str(self.vault))
        self.assertEqual(result["runtime"], str(self.vault / ".runtime"))
        self.assertEqual(result["home"], str(self.vault / "Home.md"))
        self.assertGreater(result["filesChanged"], 0)
        self.assertTrue((self.vault / ".agents/skills/brain-ask/SKILL.md").is_file())
        self.assertFalse(any((self.vault / "Notes").iterdir()))
        (self.vault / codex_vault.ENTRYPOINT).write_bytes(b"raise SystemExit('owner copy should never run')")
        (self.vault / "Home.md").rename(self.vault / "My home.md")
        snapshot = self.snapshot()
        for action in ("inspect", "connect"):
            result = self.run_helper(action)
            self.assertEqual(result["state"], "installed")
            self.assertEqual(result["filesChanged"], 0)
            self.assertIsNone(result["home"])
        self.assertIn("connect", self.run_helper("create", success=False)["error"])
        self.assertEqual(self.snapshot(), snapshot)
        (self.vault / codex_vault.BASELINE).unlink()
        self.assertEqual(self.run_helper("connect")["filesChanged"], 0)
        self.assertFalse((self.vault / codex_vault.BASELINE).exists())
        (self.vault / ".agents").rename(self.vault / ".runtime/.agents")
        self.assertEqual(self.run_helper("connect")["skills"], str(self.vault / ".runtime/.agents/skills"))
        shutil.rmtree(self.vault / ".runtime/.agents")
        custom = self.vault / ".agents/skills/brain-custom/SKILL.md"
        custom.parent.mkdir(parents=True)
        custom.write_text("Owner skill")
        self.assertEqual(self.run_helper("inspect")["state"], "incomplete")
        self.assertIn("неполной", self.run_helper("connect", success=False)["error"])

    def test_inspect_missing_packaged_module_without_overwriting_owner_edits(self):
        self.run_helper("create")
        missing = self.vault / ".runtime/second_brain/planning.py"
        original = missing.read_bytes()
        missing.unlink()
        partial = self.snapshot()
        inspection = self.run_helper("inspect")
        self.assertEqual(inspection["state"], "incomplete")
        self.assertIn(".runtime/second_brain/planning.py", inspection["problem"])
        self.assertIn("ZIP", self.run_helper("connect", success=False)["error"])
        self.assertEqual(self.snapshot(), partial)
        missing.write_bytes(original + b"\n# owner edit\n")
        self.assertEqual(self.run_helper("inspect")["state"], "installed")

    def test_existing_empty_folder_and_unrecognized_source_directory(self):
        self.assertIn("абсолютный", self.run_helper("inspect", "relative", success=False)["error"])
        self.vault.mkdir()
        self.assertEqual(self.run_helper("inspect")["state"], "empty")
        self.assertIn("create", self.run_helper("connect", success=False)["error"])
        self.assertEqual(self.run_helper("create")["state"], "installed")
        source = self.base / "source"
        source.mkdir()
        (source / "README.md").write_text("Some readme.")
        (source / "pyproject.toml").touch()
        self.assertEqual(self.run_helper("inspect", source)["state"], "unrecognized")
        self.assertIn("Markdown", self.run_helper("connect", source, success=False)["error"])
        self.assertFalse((source / ".runtime").exists())
        for marker in ("second_brain/__main__.py", "tools/build_package.py"):
            (source / marker).parent.mkdir()
            (source / marker).touch()
        (source / ".obsidian").mkdir()
        self.assertEqual(self.run_helper("inspect", source)["state"], "unrecognized")

    def test_deep_markdown_in_git_vault_and_nested_project_without_vault_notes(self):
        hidden = self.vault / ".git"
        hidden.mkdir(parents=True)
        (hidden / "internal.md").touch()
        project = self.vault / "code"
        project.mkdir()
        (project / "pyproject.toml").touch()
        (project / "architecture.md").touch()
        self.assertEqual(self.run_helper("inspect")["state"], "unrecognized")
        topic = self.vault / "Личное/Путешествия/Осень"
        topic.mkdir(parents=True)
        note = topic / "Прага.md"
        note.write_bytes(b"Owner itinerary.\r\n")
        self.assertEqual(self.run_helper("inspect")["state"], "markdown")
        self.assertEqual(self.run_helper("connect")["state"], "installed")
        self.assertEqual(note.read_bytes(), b"Owner itinerary.\r\n")

    def test_connect_existing_obsidian_and_markdown_preserves_notes_and_settings(self):
        for marker in (".obsidian", "Notes"):
            with self.subTest(marker=marker):
                self.vault = self.base / marker.strip(".")
                directory = self.vault / marker
                directory.mkdir(parents=True)
                name = "app.json" if marker == ".obsidian" else "Записано.md"
                (directory / name).write_bytes(b"owner data\r\n")
                (self.vault / "Home.md").write_bytes(b"my home")
                (self.vault / "AGENTS.md").write_bytes(b"owner rules\n")
                self.assertEqual(self.run_helper("inspect")["state"], "obsidian" if marker == ".obsidian" else "markdown")
                self.assertIn("connect", self.run_helper("create", success=False)["error"])
                self.assertEqual(self.run_helper("connect")["state"], "installed")
                self.assertEqual((directory / name).read_bytes(), b"owner data\r\n")
                self.assertEqual((self.vault / "Home.md").read_bytes(), b"my home")
                self.assertTrue((self.vault / "AGENTS.md").read_bytes().startswith(b"owner rules\n"))
                self.assertEqual(self.run_helper("connect")["filesChanged"], 0)

    def test_rejects_partial_install_and_preserves_conflicting_obsidian_plugin(self):
        runtime = self.vault / ".runtime"
        runtime.mkdir(parents=True)
        self.assertEqual(self.run_helper("inspect")["state"], "incomplete")
        self.assertIn("неполной", self.run_helper("connect", success=False)["error"])
        runtime.rmdir()
        plugin = self.vault / ".obsidian/plugins/obsidian-gantt/main.js"
        plugin.parent.mkdir(parents=True)
        plugin.write_text("owner version")
        self.assertIn("main.js", self.run_helper("connect", success=False)["error"])
        self.assertFalse(runtime.exists())
        self.assertEqual(plugin.read_text(), "owner version")
        alias = self.base / "alias"
        try:
            alias.symlink_to(self.vault, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        self.assertIn("ссылки", self.run_helper("connect", alias, success=False)["error"])

    def test_create_checks_destination_again_under_installer_lock(self):
        self.vault.mkdir()
        real_installer = codex_vault.runpy.run_path

        def simulate_owner_writing_before_lock(script):
            api = real_installer(script)
            (self.vault / "Личная запись.md").write_bytes(b"owner added a note")
            return api

        with patch.object(codex_vault.runpy, "run_path", side_effect=simulate_owner_writing_before_lock):
            with self.assertRaisesRegex(ValueError, "пустую"):
                codex_vault.install_bundle(self.vault, "create", self.archive)
        self.assertEqual(self.snapshot(), {Path("Личная запись.md"): b"owner added a note"})


if __name__ == "__main__":
    unittest.main()
