"""Verify that skill updates and the offline installer preserve owner decisions."""
from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from second_brain.vault import skills_install, vault_starter
from tools import build_package, install


class SkillsUpgradeTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def test_gantt_update_replaces_old_guidance_and_preserves_owner_instructions(self) -> None:
        package = self.root / "package"
        with ZipFile(build_package.ROOT / "dist/second-brain.zip") as archive:
            archive.extractall(package)
        for updater in ("package", "zip"):
            with self.subTest(updater=updater):
                vault = self.root / ("vault-" + updater)
                vault.mkdir()
                skills_install.install_skills(vault, language="ru")
                agents = vault / "AGENTS.md"
                owner = b"# Local rules\r\nUse ./brain and .agents/skills\r\n"
                agents.write_bytes(owner)
                plan = vault / ".agents/skills/brain-plan"
                manifest = vault / skills_install.MANIFEST_PATH
                previous = json.loads(manifest.read_bytes())
                for rel in ("SKILL.md", "references/readiness-estimates.md", "references/schedule.md"):
                    target = plan / rel
                    old = "вынеся на подтверждение владельца".encode()
                    target.write_bytes(old)
                    previous["files"][target.relative_to(vault).as_posix()] = hashlib.sha256(old).hexdigest()
                manifest.write_text(json.dumps(previous), encoding="utf-8")

                def update() -> int:
                    if updater == "zip":
                        return install.install(package, vault)["filesChanged"]
                    return skills_install.install_skills(vault)["filesChanged"]

                self.assertEqual(update(), 4)  # Three managed files and their manifest.
                self.assertEqual(update(), 0)
                self.assertEqual(agents.read_bytes(), owner)
                skill = (plan / "SKILL.md").read_text(encoding="utf-8")
                estimates = (plan / "references/readiness-estimates.md").read_text(encoding="utf-8")
                schedule = (plan / "references/schedule.md").read_text(encoding="utf-8")
                self.assertIn("разобранные Входящие", skill)
                self.assertIn("Без новых фактов сохрани значения", skill)
                for rule in ("Не обнуляй подтверждённый прогресс", "прежде пустой строки", "датированное основание",
                             "Подтверждение владельца не требуется", "управленческое решение", "по запросу, без дублей"):
                    self.assertIn(rule, estimates)
                self.assertNotIn("вынеся на подтверждение владельца", estimates)
                self.assertIn("Без основания сохрани дату или пустое поле", schedule)
                self.assertNotIn("Если решение или дата неоднозначны, уточни у владельца", schedule)

    def test_only_exact_gateway_starter_is_upgraded_in_both_installers(self) -> None:
        package = self.root / "package"
        with ZipFile(build_package.ROOT / "dist/second-brain.zip") as archive:
            archive.extractall(package)
        old = b"# Second Brain\nUse second-brain-gateway.\n"
        new = "# Second Brain\nUse second-brain --vault .\n"
        known = ((len(old), hashlib.sha256(old).hexdigest(), new),)
        for updater in (skills_install, install):
            with self.subTest(updater=updater), patch.object(vault_starter, "_LEGACY_STARTERS", known):
                vault = self.root / updater.__name__
                vault.mkdir()
                skills_install.install_skills(vault, language="en")
                agents = vault / "AGENTS.md"
                before, after = b"# Local\r\n", b"Keep this.\r\n"
                agents.write_bytes(before + old.replace(b"\n", b"\r\n") + after)

                def update() -> dict:
                    if updater is install:
                        return install.install(package, vault)
                    return skills_install.install_skills(vault, language="en")

                if updater is install:
                    backup = self.root / "backup"
                    self.assertEqual(install.install(package, vault, backup)["instructionsReview"], [])
                    self.assertEqual((backup / "AGENTS.md").read_bytes(), before + old.replace(b"\n", b"\r\n") + after)
                else:
                    self.assertEqual(update()["instructionsReview"], [])
                self.assertEqual(agents.read_bytes(), before + new.encode().replace(b"\n", b"\r\n") + after)
                self.assertEqual(update()["filesChanged"], 0)
                edited = old.replace(b"Use", b"Always use")
                agents.write_bytes(edited)
                self.assertEqual(update()["instructionsReview"], ["AGENTS.md"])
                self.assertEqual(agents.read_bytes(), edited)

    def test_retirement_keeps_local_overrides_in_both_installers(self) -> None:
        package = self.root / "package"
        output = self.root / "skills.zip"
        build_package.build_package(build_package.ROOT, output)
        with ZipFile(output) as archive:
            archive.extractall(package)
        for updater in ("package", "zip"):
            with self.subTest(updater=updater):
                vault = self.root / ("vault-" + updater)
                vault.mkdir()
                skills_install.install_skills(vault, language="en")
                manifest = vault / skills_install.MANIFEST_PATH
                previous = json.loads(manifest.read_bytes())
                old = vault / ".agents/skills/brain-retired"
                old.mkdir()
                for name in ("SKILL.md", "manual.md"):
                    path = old / name
                    path.write_bytes(b"old")
                    previous["files"][path.relative_to(vault).as_posix()] = hashlib.sha256(b"old").hexdigest()
                (old / "manual.md").write_bytes(b"custom")
                manifest.write_text(json.dumps(previous), encoding="utf-8")
                (vault / "AGENTS.md").write_bytes(b"Use ./brain and .agents/skills")
                (vault / "CLAUDE.md").write_bytes(b"Local rules")
                if updater == "zip":
                    install.install(package, vault)
                else:
                    self.assertEqual(skills_install.install_skills(vault, force=True)["filesChanged"], 2)
                self.assertFalse((old / "SKILL.md").exists())
                self.assertEqual((old / "manual.md").read_bytes(), b"custom")
                self.assertEqual((vault / "AGENTS.md").read_bytes(), b"Use ./brain and .agents/skills")
                self.assertEqual((vault / "CLAUDE.md").read_bytes(), b"Local rules")
                self.assertNotIn("brain-retired", manifest.read_text(encoding="utf-8"))
                self.assertEqual(skills_install.install_skills(vault)["filesChanged"], 0)

    def test_first_install_recognizes_legacy_instructions(self) -> None:
        for i, marker in enumerate(("./brain", ".runtime")):
            vault = self.root / str(i)
            vault.mkdir()
            text = f"Read .agents/skills and use {marker}."
            (vault / "AGENTS.md").write_text(text, encoding="utf-8")
            skills_install.install_skills(vault)
            self.assertEqual((vault / "AGENTS.md").read_text(encoding="utf-8"), text)

    def test_retirement_cannot_delete_a_file_outside_managed_skills(self) -> None:
        skills_install.install_skills(self.root)
        manifest = self.root / skills_install.MANIFEST_PATH
        previous = json.loads(manifest.read_bytes())
        manual = self.root / "notes.md"
        manual.write_bytes(b"manual")
        previous["files"]["notes.md"] = hashlib.sha256(b"manual").hexdigest()
        manifest.write_text(json.dumps(previous), encoding="utf-8")
        with self.assertRaises(ValueError):
            skills_install.install_skills(self.root, force=True)
        self.assertEqual(manual.read_bytes(), b"manual")

    def test_unknown_package_link_aborts_before_writing(self) -> None:
        source = self.root / "source"
        shutil.copytree(skills_install.skills_source_dir(), source)
        (source / "brain-start/SKILL.md").write_bytes(b"[missing](missing.md)")
        with patch.object(skills_install, "skills_source_dir", return_value=source):
            with self.assertRaisesRegex(ValueError, "missing.md"):
                skills_install.install_skills(self.root)
        self.assertFalse((self.root / ".agents").exists())
