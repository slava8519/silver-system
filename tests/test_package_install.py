import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tools import install


REPO = Path(__file__).resolve().parents[1]
SKILL = ".agents/skills/brain-example/SKILL.md"
REF = ".agents/skills/brain-example/references/sample.md"
EXTRA = ".agents/skills/brain-example/references/retired.md"


class PackageInstallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.vault = self.base / "My Vault"
        self.package = self.base / "Package"
        self.package.mkdir()
        self.payload = self.package / "payload"
        self.payload.mkdir()
        shutil.copyfile(REPO / "tools/install.py", self.package / "install.py")
        shutil.copyfile(REPO / "second_brain/vault/vault_starter.py", self.package / "vault_starter.py")
        self.put(SKILL, b"official skill\n")
        self.put(REF, b"version 1")
        self.put(EXTRA, b"retired")
        self.seal()

    def test_lock_rejects_shared_directory_and_aliased_inode(self):
        if os.name != "posix":
            return
        with mock.patch.object(install.tempfile, "gettempdir", return_value=str(self.base)):
            with install.install_lock(self.vault):
                pass
            folder = self.base / f"second-brain-install-{os.getuid()}"
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
            lock, = folder.glob("*.lock")
            os.link(lock, self.base / "other")
            with self.assertRaises(install.InstallError), install.install_lock(self.vault):
                self.fail("Aliased inode accepted")
            lock.unlink()
            lock.symlink_to(self.base / "other")
            with self.assertRaises(install.InstallError), install.install_lock(self.vault):
                self.fail("Symlink accepted")
            lock.unlink()
            folder.chmod(0o755)
            with self.assertRaises(install.InstallError), install.install_lock(self.vault):
                self.fail("Non-private lock directory accepted")

    def put(self, rel, value):
        path = self.payload / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)

    def seal(self):
        doc = {"schema_version": 1, "files": {
            p.relative_to(self.payload).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in self.payload.rglob("*") if p.is_file()
        }, "source_files": {REF: hashlib.sha256(b"source version").hexdigest()}}
        (self.package / "manifest.json").write_text(json.dumps(doc), encoding="utf-8")
        return doc

    def command(self, *args, success=True):
        run = subprocess.run([sys.executable, str(self.package / "install.py"), str(self.vault), *map(str, args)],
                             cwd=self.base, capture_output=True, text=True, timeout=45)
        if success:
            self.assertEqual(run.returncode, 0, run.stderr)
            return json.loads(run.stdout)
        self.assertNotEqual(run.returncode, 0, run.stdout)
        return run.stderr

    def all_bytes(self):
        return {p.relative_to(self.vault): p.read_bytes() for p in self.vault.rglob("*") if p.is_file()}

    def test_fresh_install_repeat_and_existing_user_instructions(self):
        self.vault.mkdir()
        (self.vault / "AGENTS.md").write_bytes(b"# Existing\r\nOwner text.\r\n")
        (self.vault / "CLAUDE.md").write_bytes(b"# My instructions\n")
        output = self.command()
        self.assertEqual(output["vault"], str(self.vault))
        agent = (self.vault / "AGENTS.md").read_bytes()
        self.assertTrue(agent.startswith(b"# Existing\r\nOwner text.\r\n"))
        self.assertIn(b".agents/skills/", agent)
        self.assertIn(b"second-brain", agent)
        self.assertNotIn(b".runtime", agent)
        self.assertEqual((self.vault / "CLAUDE.md").read_text().count("@AGENTS.md"), 1)
        self.assertEqual((self.vault / install.BASE).read_bytes(), install.json_bytes(self.seal()))
        self.assertFalse((self.vault / ".runtime").exists())
        self.assertFalse((self.vault / ".obsidian").exists())
        self.assertTrue((self.vault / "Home.md").is_file())
        self.assertTrue((self.vault / SKILL).is_file())
        before = self.all_bytes()
        self.assertEqual(self.command()["filesChanged"], 0)
        self.assertEqual(self.all_bytes(), before)
        result = subprocess.check_output([sys.executable, "-B", "-m", "second_brain", "--vault", str(self.vault),
                                          "overview", "--brief"], cwd=REPO, text=True)
        self.assertEqual(json.loads(result)["counts"]["direction"], 0)

    def test_first_install_language_for_empty_vaults_survives_updates(self):
        for language, other, start, home in (
            ("ru", "en", "# С чего начать", "# Мой второй мозг"),
            ("en", "ru", "# Getting started", "# My Second Brain"),
        ):
            with self.subTest(language=language):
                self.vault = self.base / (language + "-work")
                self.command("--lang", language)
                self.assertEqual((self.vault / "Home.md").read_text(encoding="utf-8").splitlines()[0], home)
                self.assertEqual((self.vault / "Start-Here.md").read_text(encoding="utf-8").splitlines()[0], start)
                self.assertEqual((self.vault / "Settings/interface-language.txt").read_text().strip(), language)
                before = self.all_bytes()
                self.assertEqual(self.command("--lang", other)["filesChanged"], 0)
                self.assertEqual(self.all_bytes(), before)

    def test_demo_flag_is_no_longer_supported(self):
        self.command("--demo", success=False)
        self.assertFalse(self.vault.exists())

    def test_update_preserves_user_files_removed_pages_settings_and_unknown_files(self):
        self.command()
        for name in (SKILL, "AGENTS.md", "CLAUDE.md", ".agents/skills/brain-example/private.md"):
            (self.vault / name).write_bytes(b"my edits")
        (self.vault / "Home.md").rename(self.vault / "Personal Home.md")
        (self.vault / "Start-Here.md").unlink()
        self.put(REF, b"version 2")
        (self.payload / EXTRA).unlink()
        self.seal()
        self.command()
        self.assertFalse((self.vault / EXTRA).exists())
        self.assertEqual((self.vault / REF).read_bytes(), b"version 2")
        self.assertFalse((self.vault / "Home.md").exists())
        self.assertFalse((self.vault / "Start-Here.md").exists())
        for name in (SKILL, "AGENTS.md", "CLAUDE.md", ".agents/skills/brain-example/private.md"):
            self.assertEqual((self.vault / name).read_bytes(), b"my edits")

    def test_legacy_runtime_and_plugin_upgrade_retires_unmodified_files_and_preserves_edits(self):
        def seed_legacy_vault(target, *, with_edits):
            files = {
                ".runtime/README.md": b"old readme",
                ".runtime/second_brain/__main__.py": b"# old runtime",
                ".runtime/docs/guide.md": b"old guide",
                install.LEGACY_PLUGIN + "main.js": b"// old plugin",
                install.LEGACY_PLUGIN + "manifest.json": b"{}",
                install.LEGACY_PLUGIN + "server.js": b"// old server",
                install.LEGACY_PLUGIN + "styles.css": b"/* old css */",
                SKILL: b"old skill\n",
            }
            manifest_files = {}
            for rel, raw in files.items():
                path = target / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
                manifest_files[rel] = hashlib.sha256(raw).hexdigest()
            legacy_manifest = {"schema_version": 1, "files": manifest_files, "source_files": {}}
            (target / install.LEGACY_BASE).write_text(json.dumps(legacy_manifest), encoding="utf-8")
            (target / "AGENTS.md").write_bytes(b"Owner AGENTS\n")
            if with_edits:
                (target / ".runtime/docs/guide.md").write_bytes(b"owner edited guide")
                (target / ".runtime/docs/custom.md").write_bytes(b"untracked owner note")
                (target / (install.LEGACY_PLUGIN + "data.json")).write_bytes(b'{"custom": true}')

        # Case 1: clean legacy vault -> .runtime and obsidian-gantt plugin are fully removed.
        self.vault = self.base / "LegacyClean"
        seed_legacy_vault(self.vault, with_edits=False)
        self.command()
        self.assertFalse((self.vault / ".runtime").exists())
        self.assertFalse((self.vault / install.LEGACY_PLUGIN.rstrip("/")).exists())
        self.assertEqual((self.vault / SKILL).read_bytes(), b"official skill\n")
        self.assertEqual((self.vault / "AGENTS.md").read_bytes(), b"Owner AGENTS\n")
        self.assertTrue((self.vault / install.BASE).is_file())
        self.assertEqual(self.command()["filesChanged"], 0)

        # Case 2: legacy vault with owner edits -> unmodified retired files backed up & removed, edits preserved.
        self.vault = self.base / "LegacyEdited"
        seed_legacy_vault(self.vault, with_edits=True)
        backup = self.base / "LegacyBackup"
        self.command("--backup-dir", backup)
        self.assertFalse((self.vault / ".runtime/second_brain/__main__.py").exists())
        self.assertFalse((self.vault / install.LEGACY_BASE).exists())
        self.assertFalse((self.vault / (install.LEGACY_PLUGIN + "main.js")).exists())
        self.assertEqual((self.vault / ".runtime/docs/guide.md").read_bytes(), b"owner edited guide")
        self.assertEqual((self.vault / ".runtime/docs/custom.md").read_bytes(), b"untracked owner note")
        self.assertEqual((self.vault / (install.LEGACY_PLUGIN + "data.json")).read_bytes(), b'{"custom": true}')
        self.assertEqual((backup / ".runtime/second_brain/__main__.py").read_bytes(), b"# old runtime")
        self.assertEqual((backup / (install.LEGACY_PLUGIN + "main.js")).read_bytes(), b"// old plugin")
        self.assertTrue((backup / install.LEGACY_BASE).is_file())
        self.assertEqual(self.command()["filesChanged"], 0)

    def test_conflict_detected_before_any_change_and_backup_cannot_override_known_edit(self):
        self.command()
        (self.vault / REF).write_bytes(b"manual")
        before = self.all_bytes()
        self.put(REF, b"upstream changed too")
        self.put(SKILL, b"new skill")
        self.seal()
        backup = self.base / "backup"
        self.assertIn(REF, self.command("--backup-dir", backup, success=False))
        self.assertFalse(backup.exists())
        self.assertEqual(self.all_bytes(), before)

    def test_legacy_backup_and_migration_preserve_custom_skill_versions(self):
        self.command()
        (self.vault / install.BASE).unlink()
        (self.vault / REF).write_bytes(b"previous ref")
        (self.vault / "AGENTS.md").write_bytes(b"Use second-brain and .agents/skills.")
        nested = self.vault / (".runtime/" + SKILL)
        nested.parent.mkdir(parents=True)
        nested.write_bytes(b"handwritten only in old runtime")
        (nested.parent / "personal.txt").write_bytes(b"owner reference")
        before = self.all_bytes()
        self.assertIn("--backup-dir", self.command(success=False))
        self.assertEqual(self.all_bytes(), before)
        backup = self.base / "external backup"
        self.command("--backup-dir", backup)
        self.assertEqual((backup / REF).read_bytes(), b"previous ref")
        self.assertEqual((self.vault / REF).read_bytes(), b"version 1")
        self.assertEqual((self.vault / SKILL).read_bytes(), b"handwritten only in old runtime")
        self.assertEqual((self.vault / SKILL).with_name("personal.txt").read_bytes(), b"owner reference")
        self.assertFalse((self.vault / ".runtime").exists())
        self.assertEqual((self.vault / "AGENTS.md").read_bytes(), b"Use second-brain and .agents/skills.")
        self.assertEqual(self.command()["filesChanged"], 0)

    def test_both_divergent_skill_copies_abort_and_leave_owner_data_untouched(self):
        self.command()
        (self.vault / install.BASE).unlink()
        nested = self.vault / (".runtime/" + SKILL)
        nested.parent.mkdir(parents=True)
        nested.write_bytes(b"runtime edit")
        (self.vault / SKILL).write_bytes(b"root edit")
        before = self.all_bytes()
        self.assertIn("две разные", self.command("--backup-dir", self.base / "back", success=False))
        self.assertEqual(self.all_bytes(), before)

    def test_identical_legacy_overrides_stay_active_even_with_a_backup(self):
        self.command()
        (self.vault / install.BASE).unlink()
        nested = self.vault / (".runtime/" + SKILL)
        nested.parent.mkdir(parents=True)
        nested.write_bytes(b"one manual skill")
        (self.vault / SKILL).write_bytes(nested.read_bytes())
        (self.vault / REF).write_bytes(b"old ref")
        backup = self.base / "backup"
        self.command("--backup-dir", backup)
        self.assertEqual((self.vault / SKILL).read_bytes(), b"one manual skill")
        self.assertFalse(nested.exists())
        self.assertEqual(self.command("--backup-dir", backup)["filesChanged"], 0)

    def test_independent_user_skill_moves_without_becoming_package_owned(self):
        self.command()
        (self.vault / install.BASE).unlink()
        name = ".agents/skills/my-notes/SKILL.md"
        root_skill = self.vault / name
        old_skill = self.vault / (".runtime/" + name)
        old_skill.parent.mkdir(parents=True)
        (old_skill.parent / "empty").mkdir()
        old_skill.write_bytes(b"owner skill")
        script = old_skill.parent / "run.sh"
        script.write_bytes(b"#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
        side = self.vault / ".runtime/.agents/owner.txt"
        side.write_bytes(b"unrelated file")
        root_skill.parent.mkdir(parents=True)
        root_skill.write_bytes(b"different version")
        before = self.all_bytes()
        self.assertIn("две разные", self.command(success=False))
        self.assertEqual(self.all_bytes(), before)
        root_skill.unlink()
        self.command()
        self.assertEqual(root_skill.read_bytes(), b"owner skill")
        if os.name != "nt":
            self.assertEqual((root_skill.parent / "run.sh").stat().st_mode & 0o777, 0o755)
        self.assertNotIn(name, json.loads((self.vault / install.BASE).read_text())["files"])
        self.assertFalse((self.vault / ".runtime/.agents/skills").exists())
        self.assertEqual(side.read_bytes(), b"unrelated file")
        root_skill.write_bytes(b"new owner edit")
        self.assertEqual(self.command()["filesChanged"], 0)
        self.assertEqual(root_skill.read_bytes(), b"new owner edit")

    def test_interrupted_legacy_install_reuses_verified_backup_and_preserves_override(self):
        class PowerLoss(BaseException):
            pass
        for stop in (install.BASE, ".runtime/" + SKILL):
            with self.subTest(stop=stop):
                self.vault = self.base / ("Vault " + stop.split("/")[-1])
                self.command()
                (self.vault / install.BASE).unlink()
                nested = self.vault / (".runtime/" + SKILL)
                nested.parent.mkdir(parents=True)
                nested.write_bytes(b"owner override")
                (self.vault / REF).write_bytes(b"legacy ref")
                backup = self.base / ("Backup " + self.vault.name)
                original = install.replace
                def interrupt(path, expected, after):
                    if path == self.vault / stop:
                        raise PowerLoss()
                    original(path, expected, after)
                with mock.patch.object(install, "replace", side_effect=interrupt), self.assertRaises(PowerLoss):
                    install.install(self.package, self.vault, backup_dir=backup)
                self.assertEqual((self.vault / SKILL).read_bytes(), b"owner override")
                # Reuse must reject a damaged backup before touching the vault.
                before = self.all_bytes()
                (backup / REF).write_bytes(b"corrupt")
                self.assertIn("резервной копии", self.command("--backup-dir", backup, success=False))
                self.assertEqual(self.all_bytes(), before)
                (backup / REF).write_bytes(b"legacy ref")
                self.command("--backup-dir", backup)
                self.assertFalse(nested.exists())
                self.assertEqual((self.vault / SKILL).read_bytes(), b"owner override")
                self.assertEqual((backup / SKILL).read_bytes(), b"official skill\n")
                self.assertEqual(self.command()["filesChanged"], 0)

    def test_corrupt_payload_unexpected_path_and_external_link_fail_before_write(self):
        self.put(REF, b"corruption")
        self.assertIn(REF, self.command(success=False))
        self.assertFalse(self.vault.exists())
        doc = self.seal()
        doc["files"]["Notes/owner.md"] = hashlib.sha256(b"").hexdigest()
        (self.package / "manifest.json").write_text(json.dumps(doc))
        self.assertIn("Notes/owner.md", self.command(success=False))
        self.assertFalse(self.vault.exists())
        self.seal()
        self.vault.mkdir()
        outside = self.base / "outside"
        outside.mkdir()
        try:
            (self.vault / ".agents").symlink_to(outside, target_is_directory=True)
        except OSError as error:
            self.skipTest(str(error))
        self.assertIn("Ссылка", self.command(success=False))
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(list(self.vault.iterdir()), [self.vault / ".agents"])

    def test_manifest_rejects_nonportable_and_user_owned_destinations(self):
        doc = self.seal()
        for name in ("../Notes/demo.md", ".agents/skills/brain-example/../demo.md",
                     ".agents/skills/brain-example/COM1.txt", ".agents/skills/brain-example/a:b",
                     ".agents/skills/brain-example/ab.", ".runtime/second_brain/__main__.py",
                     install.LEGACY_PLUGIN + "main.js", install.LEGACY_PLUGIN + "data.json",
                     install.BASE, ".agents/skills/brain-example/references/SAMPLE.md"):
            with self.subTest(name=name):
                altered = {**doc, "files": {**doc["files"], name: hashlib.sha256(b"").hexdigest()}}
                (self.package / "manifest.json").write_text(json.dumps(altered))
                self.command(success=False)
                self.assertFalse(self.vault.exists())

    def test_write_failure_rolls_back_and_can_be_retried(self):
        self.command()
        self.put(REF, b"updated")
        self.put(EXTRA, b"updated too")
        self.seal()
        before = self.all_bytes()
        original = install.replace
        def fail_once(path, expected, after):
            if path == self.vault / REF and after == b"updated":
                raise OSError("simulated full disk")
            return original(path, expected, after)
        with mock.patch.object(install, "replace", side_effect=fail_once), self.assertRaisesRegex(OSError, "disk"):
            install.install(self.package, self.vault)
        self.assertEqual(self.all_bytes(), before)
        self.command()
        self.assertEqual((self.vault / REF).read_bytes(), b"updated")

    def test_install_falls_back_when_hardlinks_are_not_supported(self):
        import errno

        def refuse_link(src, dst):
            raise OSError(errno.ENOTSUP, "Operation not supported")

        with mock.patch.object(os, "link", side_effect=refuse_link):
            result = install.install(self.package, self.vault)
        self.assertGreater(result["filesChanged"], 0)
        self.assertEqual((self.vault / SKILL).read_bytes(), b"official skill\n")


if __name__ == "__main__":
    unittest.main()
