import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import build_codex_plugin, build_package


ROOT = Path(__file__).resolve().parents[1]


class CodexPluginBuildTests(unittest.TestCase):
    def test_local_marketplace_is_portable_and_bundles_the_standard_installer(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            output = folder / "Каталог с пробелами"
            result = subprocess.run(
                [sys.executable, str(ROOT / "tools/build_codex_plugin.py"), "--output", str(output)],
                cwd=folder, capture_output=True, text=True, check=True,
            )
            self.assertEqual(Path(result.stdout.strip()), output)
            index = json.loads((output / ".agents/plugins/marketplace.json").read_text(encoding="utf-8"))
            self.assertEqual(index["name"], "second-brain-local")
            entry, = index["plugins"]
            self.assertEqual(entry["source"]["source"], "local")
            plugin = output / entry["source"]["path"]
            manifest = json.loads((plugin / "plugin.json").read_text(encoding="utf-8"))
            legacy = json.loads((plugin / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["name"], entry["name"])
            self.assertEqual(legacy["version"], manifest["version"])
            extension = manifest["extensions"]["com.openai"]
            self.assertEqual(extension["interface"]["defaultPrompt"],
                             ["Открыть админку", "Подключи моё существующее хранилище",
                              "Создай новое хранилище Второго мозга"])
            self.assertEqual(legacy["interface"], extension["interface"])
            onboarding = extension["onboardingSkill"]
            self.assertEqual(onboarding, "./skills/brain-setup/SKILL.md")
            self.assertEqual(legacy["onboardingSkill"], onboarding)
            self.assertEqual((plugin / onboarding).read_bytes(),
                             (ROOT / "plugins/second-brain" / onboarding).read_bytes())
            admin = Path("skills/brain-open-admin/SKILL.md")
            self.assertEqual((plugin / admin).read_bytes(), (ROOT / "plugins/second-brain" / admin).read_bytes())
            capture = Path("skills/brain-chat-intake/SKILL.md")
            self.assertEqual((plugin / capture).read_bytes(), (ROOT / ".agents" / capture).read_bytes())
            self.assertEqual((plugin / "scripts/codex_vault.py").read_bytes(),
                             (ROOT / "tools/codex_vault.py").read_bytes())
            self.assertEqual((plugin / "scripts/codex_admin.py").read_bytes(),
                             (ROOT / "tools/codex_admin.py").read_bytes())
            standard = folder / "standard.zip"
            build_package.build_package(ROOT, standard)
            self.assertEqual((plugin / "runtime/second-brain.zip").read_bytes(), standard.read_bytes())
            self.assertEqual(
                {p.relative_to(plugin).as_posix() for p in plugin.rglob("*") if p.is_file()},
                {"plugin.json", ".codex-plugin/plugin.json", "skills/brain-setup/SKILL.md",
                 "skills/brain-open-admin/SKILL.md", "skills/brain-chat-intake/SKILL.md",
                 "scripts/codex_vault.py", "scripts/codex_admin.py",
                 "runtime/second-brain.zip"},
            )
            build_codex_plugin.build_marketplace(ROOT, output)
            self.assertEqual((plugin / "runtime/second-brain.zip").read_bytes(), standard.read_bytes())

    def test_build_keeps_existing_files_in_an_unrelated_destination(self):
        with TemporaryDirectory() as temporary:
            output = Path(temporary) / "notes"
            output.mkdir()
            note = output / "Home.md"
            note.write_text("my notes", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Home.md"):
                build_codex_plugin.build_marketplace(ROOT, output)
            self.assertEqual(list(output.iterdir()), [note])
            self.assertEqual(note.read_text(encoding="utf-8"), "my notes")

    def test_concurrent_rebuilds_leave_both_published_versions_readable(self):
        with TemporaryDirectory() as temporary:
            output = Path(temporary) / "marketplace"
            index = output / ".agents/plugins/marketplace.json"
            build_codex_plugin.build_marketplace(ROOT, output)
            first = json.loads(index.read_text(encoding="utf-8"))["plugins"][0]["source"]["path"]
            helper = Path("scripts/codex_vault.py")
            original = build_package.source_bytes

            def changed_helper(root, name):
                data = original(root, name)
                return data + b"\n# second build\n" if name == "tools/codex_vault.py" else data

            with patch.object(build_package, "source_bytes", changed_helper), ThreadPoolExecutor(3) as pool:
                builds = [pool.submit(build_codex_plugin.build_marketplace, ROOT, output) for _ in range(3)]
                for build in builds:
                    self.assertEqual(build.result(), output)
            second = json.loads(index.read_text(encoding="utf-8"))["plugins"][0]["source"]["path"]
            self.assertNotEqual(second, first)
            self.assertEqual((output / first / helper).read_bytes(), original(ROOT, "tools/codex_vault.py"))
            self.assertEqual((output / second / helper).read_bytes(), changed_helper(ROOT, "tools/codex_vault.py"))
