import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

from second_brain.core import storage
from second_brain.vault.skills_install import install_skills
from tools import build_package, install


ROOT = Path(__file__).resolve().parents[1]


class PackageBuildTests(unittest.TestCase):
    def test_cli_instructions_match_both_installers_without_rewriting_local_rules(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "package"
            with ZipFile(ROOT / "dist/second-brain.zip") as archive:
                archive.extractall(package)
            for language in ("ru", "en"):
                with self.subTest(language=language):
                    target = root / ("zip-" + language)
                    subprocess.run([sys.executable, str(package / "install.py"), str(target), "--lang", language],
                                   cwd=root, check=True, capture_output=True)
                    vault = storage.initialize(root / ("core-" + language), language=language)
                    self.assertEqual(install_skills(vault, language=language)["skillsCount"], 18)
                    for name in ("AGENTS.md", "CLAUDE.md", install.BASE):
                        self.assertEqual((vault / name).read_bytes(), (target / name).read_bytes())
                    instructions = (vault / "AGENTS.md").read_text(encoding="utf-8")
                    self.assertNotIn("second-brain-gateway", instructions)
                    for token in ("second-brain --vault .", "--arrival-view boundary", "--arrival-view table",
                                  "--project-title", "--direction-title", "--details calculation", "inbox-new",
                                  "plan-summary", "People/*.md", "Settings/Owner.md", "personal=false", "Drafts/"):
                        self.assertIn(token, instructions)
                    gantt_rules = (
                        ("Гант (brain-plan)", "разобранные Входящие", "Без новых фактов сохрани значения",
                         "не запрашивай статусы и даты", "существенном неразрешённом противоречии", "выбор владельца")
                        if language == "ru" else
                        ("Gantt updates (brain-plan)", "processed Inbox", "Without new facts keep existing values",
                         "Do not ask the owner to collect", "material unresolved conflict",
                         "decision the owner must make")
                    )
                    for rule in gantt_rules:
                        self.assertIn(rule, instructions)
                    for skill in (vault / ".agents/skills").glob("*/SKILL.md"):
                        text = skill.read_text(encoding="utf-8")
                        self.assertIn("second-brain --vault", text, skill)
                        if skill.parent.name == "brain-gateway":
                            self.assertIn("only for reading external sources", text)
                        for doc in skill.parent.rglob("*.md"):
                            self.assertNotRegex(
                                doc.read_text(encoding="utf-8"),
                                r"adjust_inbox_size|\b(?:record_get|record_write|record_lifecycle|"
                                r"vault_inspect|vault_overview|vault_check|vault_search|read_lines|open_web|"
                                r"project_updates|(?:task|plan|okr|inbox|report|people)_(?:read|manage))\b",
                                doc,
                            )
                    for name in ("AGENTS.md", "CLAUDE.md"):
                        with (vault / name).open("ab") as stream:
                            stream.write(b"\nOwner rule\n")
                    self.assertEqual(install_skills(vault, language=language)["filesChanged"], 0)
                    for name in ("AGENTS.md", "CLAUDE.md"):
                        self.assertTrue((vault / name).read_bytes().endswith(b"Owner rule\n"))

    def test_builtin_reads_preserve_scope_evidence_and_write_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            for language, before_write in (("ru", "перед записью"), ("en", "before writes")):
                with self.subTest(language=language):
                    root = storage.initialize(Path(temporary) / language, language=language)
                    install_skills(root, language=language)
                    text = (root / "AGENTS.md").read_text(encoding="utf-8")
                    self.assertLessEqual(len(text.encode("utf-8")), 4608)
                    self.assertIn(before_write, text)
                    source_rules = (("общей ссылки", "путь и строку", "полные ID") if language == "ru"
                                    else ("one reference", "path and line", "full IDs"))
                    for rule in source_rules:
                        self.assertIn(rule, text)
                    self.assertIn("SKILL.md", text)
                    meetings, okrs = text.split("\n- OKR (brain-plan)")
                    for token in ("brain-overview", "ifUnverified", "ifComplete", "meetingDateLine",
                                  "meetingDateQuote", "unknownItems", "vaultArchive", "--meeting-from",
                                  "--meeting-to", "--received-from", "--received-to", "selection.total"):
                        self.assertIn(token, meetings)
                    for token in ("--plan-id", "--match", "summary", "effectiveWeight", "source.line",
                                  "read-batch", "nextOffset", "record-delete", "owner-context"):
                        self.assertIn(token, okrs)

    def test_routine_read_skills_keep_detailed_procedures_available_on_demand(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            vault = storage.initialize(Path(temporary) / "vault")
            install_skills(vault)
            for name, reference, fields in (
                ("brain-ask", "evidence.md", ("search", "--brief", "truncatedFields", "owner-context")),
                ("brain-record", "projects.md", ("show ID", "--revision", "--append", "bodyMatches", "Drafts/")),
                ("brain-overview", "overview.md", ("--arrival-view", "--direction-title", "--project-title", "unknownItems")),
                ("brain-plan", "plans.md", ("calculation", "effectiveWeight", "historical", "criteriaMet")),
            ):
                with self.subTest(skill=name):
                    folder = vault / ".agents/skills" / name
                    main = (folder / "SKILL.md").read_bytes()
                    self.assertLessEqual(len(main), 6 * 1024)
                    for field in fields:
                        self.assertIn(field, main.decode())
                    self.assertIn(f"(references/{reference}", main.decode())
                    self.assertTrue((folder / "references" / reference).is_file())

    def test_installed_inbox_review_covers_answers_without_files_and_separate_gantt_queue(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            vault = storage.initialize(Path(temporary) / "vault")
            install_skills(vault)
            skills = vault / ".agents/skills"
            inbox = (skills / "brain-intake/SKILL.md").read_text()
            queue = (skills / "brain-intake/references/queue.md").read_text()
            plan = skills / "brain-plan/references"
            estimates = (plan / "readiness-estimates.md").read_text()
            plans_ref = (plan / "plans.md").read_text()
            schedule_ref = (plan / "schedule.md").read_text()
            projects_ref = (skills / "brain-record/references/projects.md").read_text()
            vault_skill = (skills / "brain-vault/SKILL.md").read_text()
            overview_skill = (skills / "brain-overview/SKILL.md").read_text()
            for word in ("inbox-new", "kind=card_question", "gantt-feedback", "glossary lookup",
                         "triageKind", "source_restricted", "source_pending", "blockedSource", "allow_zero_without_data"):
                self.assertIn(word, inbox)
            for word in ("inbox-triage --ask", "inbox-triage --resolved", "inbox-apply", "review", "stale",
                         "triageKind", "reasonCode", "source_pending", "blockedBy", "retryStopped", "allow_zero_without_data"):
                self.assertIn(word, queue)
            self.assertNotIn("мягкий `anchor`", queue)
            self.assertNotIn("anchorAdjustments", queue)
            self.assertIn("protectedTotal", (plan / "dependencies.md").read_text())
            self.assertIn("--owner-confirmed", schedule_ref)
            self.assertIn("date_basis", schedule_ref)
            for word in ("workEventId", "allow_zero_without_data", "literal_span"):
                self.assertIn(word, estimates)
            for word in ("statusGroup", "entryKind", "period"):
                self.assertIn(word, plans_ref)
            self.assertIn("deskAction", projects_ref)
            self.assertNotIn("Закрыто со стола:", projects_ref)
            self.assertIn("owner_question", vault_skill)
            self.assertIn("meetingDate", overview_skill)

    def test_distributed_skills_zip_matches_current_sources(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "rebuilt.zip"
            build_package.build_package(ROOT, output)
            hint = "Rebuild dist/second-brain.zip with python3 tools/build_package.py"
            with ZipFile(ROOT / "dist/second-brain.zip") as shipped, ZipFile(output) as rebuilt:
                self.assertCountEqual(shipped.namelist(), rebuilt.namelist(), hint)
                for name in rebuilt.namelist():
                    with self.subTest(entry=name):
                        self.assertEqual(hashlib.sha256(shipped.read(name)).digest(),
                                         hashlib.sha256(rebuilt.read(name)).digest(), hint)

    def test_fresh_package_matches_its_source_snapshot_with_and_without_base(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            for name in [*build_package.inventory(), "tools/install.py", "second_brain/vault/vault_starter.py", "second_brain/__main__.py"]:
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, path)
            output = root / "package.zip"
            build_package.build_package(source, output)
            extracted = root / "package"
            with ZipFile(output) as package:
                package.extractall(extracted)
            vault = root / "Vault"
            subprocess.run([sys.executable, str(extracted / "install.py"), str(vault)], capture_output=True, check=True)
            self.assertFalse((vault / ".runtime").exists())
            self.assertFalse((vault / ".obsidian").exists())
            self.assertTrue((vault / install.BASE).is_file())
            compare = vault / ".agents/skills/brain-update/scripts/compare.py"
            for options in ([], ["--base", str(source)]):
                result = subprocess.run([sys.executable, str(compare), "--vault", str(vault), "--target", str(source),
                                         *options], capture_output=True, text=True, check=True)
                report = json.loads(result.stdout)
                self.assertEqual((report["installation"], report["differenceCount"], report["items"]), ("recognized", 0, []))

            # The ZIP's catalog inspector must work without the checkout, lab or installed package.
            catalog = root / "catalog.json"
            tool = {"name": "read_note", "inputSchema": {"type": "object", "properties": {}}}
            catalog.write_text(json.dumps({"notes": {"tools": [tool]}}), encoding="utf-8")
            inspector = vault / ".agents/skills/brain-environment/scripts/catalog.py"
            result = subprocess.run([sys.executable, "-B", "-E", "-S", str(inspector), "inspect", str(catalog)],
                                    cwd=root, capture_output=True, text=True, check=True)
            self.assertIn("read_note", json.dumps(json.loads(result.stdout)))

    def test_build_from_unversioned_sources_is_reproducible_and_excludes_local_files(self) -> None:
        self.assertEqual(install.STARTER_FOLDERS, storage.FOLDERS)
        self.assertEqual(install.START_PAGES, storage.START_PAGES)
        self.assertEqual(install.ENGLISH_START_PAGES, storage.ENGLISH_START_PAGES)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "source"
            for source in [*build_package.inventory(), "tools/install.py", "second_brain/vault/vault_starter.py", "second_brain/vault/skills_manifest.py", "tools/build_package.py"]:
                target = root / source
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / source, target)
            for scratch in ("private/mapping.md", "local/work.md", ".git/config", "docs/notes.md",
                            "second_brain/debug.py", "second_brain/web/scratch.js",
                            ".agents/skills/brain-private/SKILL.md", ".agents/skills/brain-ask/tmp.md",
                            ".agents/skills/brain-environment/scripts/local.py",
                            ".agents/skills/brain-environment/references/personal.md",
                            ".obsidian/workspace.json"):
                path = root / scratch
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("UNPUBLISHED")
            command = [sys.executable, "tools/build_package.py"]
            subprocess.run(command, cwd=root, check=True, capture_output=True)
            first = root / "dist/second-brain.zip"
            destination = Path(temporary) / "elsewhere/ready.zip"
            os.utime(root / ".agents/skills/brain-start/SKILL.md", (1_000_000_000, 1_000_000_000))
            subprocess.run([*command, "--output", str(destination)], cwd=root, check=True, capture_output=True)
            self.assertEqual(destination.read_bytes(), first.read_bytes())

            with ZipFile(first) as package:
                names = package.namelist()
                self.assertEqual(names, sorted(set(names)))
                self.assertEqual({name.split("/")[0] for name in names},
                                 {"install.py", "vault_starter.py", "manifest.json", "START-HERE.md", "payload"})
                self.assertEqual(package.read("install.py"), (ROOT / "tools/install.py").read_bytes())
                self.assertEqual(package.read("vault_starter.py"),
                                 (ROOT / "second_brain/vault/vault_starter.py").read_bytes())
                manifest = json.loads(package.read("manifest.json"))
                self.assertEqual(manifest["schema_version"], 1)
                files = manifest["files"]
                self.assertEqual(set(files), {name[8:] for name in names if name.startswith("payload/")})
                for path, digest in files.items():
                    with self.subTest(path=path):
                        data = package.read("payload/" + path)
                        self.assertEqual(hashlib.sha256(data).hexdigest(), digest)
                        self.assertNotEqual(data, b"UNPUBLISHED")
                        self.assertTrue(path.startswith(".agents/skills/brain-"))
                        self.assertFalse(path.startswith(".runtime/"))
                        self.assertFalse(path.startswith(".obsidian/"))
                self.assertIn(".agents/skills/brain-start/SKILL.md", files)
                self.assertIn(".agents/skills/brain-analyze/SKILL.md", files)
                self.assertIn(".agents/skills/brain-analyze/references/incident.md", files)
                self.assertIn(".agents/skills/brain-chat-intake/SKILL.md", files)
                environment = ".agents/skills/brain-environment/"
                self.assertEqual({name[len(environment):] for name in files if name.startswith(environment)}, {
                    "SKILL.md", "references/clients.md", "references/context.md", "references/profile.md",
                    "scripts/environment.py", "scripts/client_config.py", "scripts/client_adapters.py",
                    "scripts/recovery.py", "scripts/catalog.py",
                })
                self.assertIn(".agents/skills/brain-update/scripts/compare.py", files)

    def test_installed_links_and_source_hashes(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "release.zip"
            build_package.build_package(ROOT, output)
            with ZipFile(output) as package:
                manifest = json.loads(package.read("manifest.json"))
                paths = set(manifest["files"])
                for source, dest in build_package.inventory().items():
                    packaged = package.read("payload/" + dest)
                    raw = (ROOT / source).read_bytes()
                    if packaged == raw:
                        self.assertNotIn(dest, manifest["source_files"])
                    else:
                        self.assertEqual(manifest["source_files"][dest], hashlib.sha256(raw).hexdigest())
                    if not dest.endswith(".md"):
                        continue
                    for url in re.findall(r"\]\((<[^>\n]+>|[^\s()]+)\)", packaged.decode()):
                        link = urlsplit(url.strip("<>"))
                        if link.scheme or link.netloc or not link.path or link.path.startswith("/"):
                            continue
                        target = posixpath.normpath(posixpath.join(posixpath.dirname(dest), unquote(link.path)))
                        with self.subTest(document=dest, link=url):
                            self.assertTrue(target in paths or any(name.startswith(target + "/") for name in paths))
                start_skill = package.read("payload/.agents/skills/brain-start/SKILL.md").decode()
                self.assertIn("(in package docs, `docs/macos-setup.md`)", start_skill)
                self.assertNotIn("../../../docs/macos-setup.md", start_skill)
                okr_ref = package.read("payload/.agents/skills/brain-plan/references/okr-progress.md").decode()
                self.assertIn("(in package docs, `docs/guide.md`)", okr_ref)
                self.assertNotIn("../../../../docs/guide.md", okr_ref)

    def test_active_skill_docs_links_rewrite_to_package_docs_text(self):
        paths = build_package.inventory()
        source = ".agents/skills/brain-start/SKILL.md"
        sample = b"[Guide](../../../docs/guide.md#one)\n```markdown\n[example](foo)\n```\n"
        self.assertEqual(
            build_package.installed_markdown(sample, source, paths),
            "Guide (in package docs, `docs/guide.md`)\n```markdown\n[example](foo)\n```\n".encode("utf-8"),
        )

    def test_required_source_symlink_is_rejected_before_a_previous_zip_is_replaced(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "repository"
            root.mkdir()
            external = Path(temporary) / "elsewhere"
            external.mkdir()
            (external / "install.py").write_text("outside the source tree")
            try:
                (root / "tools").symlink_to(external, target_is_directory=True)
            except OSError:
                self.skipTest("Creating symlinks is unavailable")
            previous = root / "release.zip"
            previous.write_bytes(b"previous")
            with self.assertRaisesRegex(ValueError, "tools/install.py"):
                build_package.build_package(root, previous)
            self.assertEqual(previous.read_bytes(), b"previous")
