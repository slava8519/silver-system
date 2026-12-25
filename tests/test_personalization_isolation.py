"""Owner settings never become ordinary evidence or general catalogue records."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import quote

from second_brain.catalog import api as catalog
from second_brain.core import evidence, fs_ops, link_sections, state_store, storage
from second_brain.people import api as people_api
from second_brain.reports import report_sources
from second_brain.search import api as search
from second_brain.vault import api as vault


MARKER = "privatecanaryxqyb"
FOLDERS = ("Preferences", "Glossary", "Workflows")


class PersonalizationIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        self.paths = [self.root / f"Settings/{folder}/private-{n}.md" for n, folder in enumerate(FOLDERS)]

    def seed(self) -> None:
        for i, path in enumerate(self.paths):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"---\ntype: preference\nid: private-{i}\n---\n{MARKER}\n", encoding="utf-8")
            state_store.write_domain(self.root, "preference", path.stem, "value", MARKER)
        state_store.write_domain(self.root, "preference", "control", "settings", MARKER)

    def test_catalogue_signature_search_and_overview_exclude_settings(self) -> None:
        for area in ("ИТ-проекты", "Личное", "Парфюмерия"):
            storage.create(self.root, "direction", area, "publiccanaryxqyb")
        original = catalog.manifest(self.root)
        search.rebuild(self.root)
        db = catalog.database_path(self.root)
        before = db.stat().st_mtime_ns
        self.seed()
        self.assertEqual(catalog.manifest(self.root), original)
        self.assertEqual(search.search(self.root, MARKER), [])
        self.assertEqual(search.unified_search(self.root, MARKER, include_snapshots=True), [])
        self.assertEqual(len(search.unified_search(self.root, "publiccanaryxqyb")), 3)
        self.assertEqual(db.stat().st_mtime_ns, before)
        search.rebuild(self.root)
        self.assertNotIn(MARKER.encode(), db.read_bytes())
        overview = vault.Workspace(self.root).overview()
        self.assertNotIn(MARKER, repr(overview))
        self.assertFalse(any(storage.is_personalization_path(item["path"]) for item in overview["folders"]))
        self.assertFalse(set(self.paths) & set(storage.iter_markdown_paths(self.root, folders=("Settings",))))

    def test_private_markdown_cannot_be_used_as_source_or_opened_through_alias(self) -> None:
        self.seed()
        ordinary = self.root / "Settings/Formats/Ordinary.md"
        ordinary.write_text("Ordinary text", encoding="utf-8")
        self.assertEqual(report_sources.verify(self.root, [{"path": "Settings/Formats/Ordinary.md", "line": 1}])
                         [0]["quote"], "Ordinary text")
        direct = [path.relative_to(self.root).as_posix() for path in self.paths]
        (self.root / "Notes/Alias.md").symlink_to(self.paths[0])
        (self.root / "Notes/Folder").symlink_to(self.paths[1].parent, target_is_directory=True)
        for ref in (*direct, "Notes/Alias.md", "Notes/Folder/private-1.md", "Notes/../" + direct[0],
                    direct[0].lower(), self.paths[0].as_posix(), "Settings/State/preferences/control.json"):
            with self.subTest(path=ref):
                item = {"path": ref, "line": 5}
                with self.assertRaises(ValueError):
                    search.read_lines(self.root, ref, 1, 5)
                with self.assertRaises(ValueError):
                    search.fragment(self.root, ref, 1, 5)
                with self.assertRaises(ValueError):
                    evidence.verify_source_line(self.root, item)
                with self.assertRaises(ValueError):
                    report_sources.verify(self.root, [item])
                self.assertIsNone(link_sections.read_card_id(self.root, ref, ("preference",)))
                with self.assertRaises(ValueError):
                    vault.Workspace(self.root).linked_record(ref)
        self.assertEqual(search.unified_search(self.root, MARKER), [])
        with self.assertRaises(FileNotFoundError):
            vault.Workspace(self.root).linked_record(self.paths[0].name, short=True)

    def test_regular_mcp_resources_prompts_and_initialization_contain_no_settings(self) -> None:
        from second_brain.mcp_server import SecondBrainMCPServer

        self.seed()
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)

        def rpc(method: str, **params: object) -> dict:
            response = server.handle_message(json.dumps(dict(jsonrpc="2.0", method=method, id=1, params=params)))
            self.assertNotIn(MARKER, repr(response))
            self.assertIsNotNone(response)
            return response

        self.assertIn("result", rpc("initialize"))
        self.assertIn("result", rpc("resources/templates/list"))
        for resource in rpc("resources/list")["result"]["resources"]:
            self.assertIn("result", rpc("resources/read", uri=resource["uri"]))
        for prompt in rpc("prompts/list")["result"]["prompts"]:
            args = {a["name"]: "sample" for a in prompt["arguments"] if a["required"]}
            self.assertIn("result", rpc("prompts/get", name=prompt["name"], arguments=args))
        for path in self.paths:
            rel = path.relative_to(self.root).as_posix()
            self.assertIn("error", rpc("resources/read", uri="vault://file/" + quote(rel, safe="")))
            result = rpc("tools/call", name="read_lines", arguments=dict(path=rel, start=1, end=5))
            self.assertTrue(result["result"]["isError"])

    def test_local_imports_cannot_republish_preferences(self) -> None:
        from second_brain.interfaces.cli import runner

        self.seed()
        alias = self.root / "Notes/Folder"
        alias.symlink_to(self.paths[1].parent, target_is_directory=True)
        command = runner.command_line()
        for action in (["inbox-file", str(self.paths[0])],
                       ["quick-capture", "--file", str(alias / self.paths[1].name)],
                       ["report-template-save", "Draft", "--body-file", str(self.paths[2]),
                        "--audience", "team", "--guidance", "test"]):
            with self.subTest(command=action[0]), self.assertRaisesRegex(ValueError, "импорта"):
                runner.run(command.parse_args(["--vault", str(self.root), *action]))
        self.assertEqual(list((self.root / "Inbox").iterdir()), [])

    def test_rename_never_rewrites_private_state_or_markdown(self) -> None:
        note = storage.read_record(storage.create(self.root, "note", "First"))
        self.seed()
        private = self.paths[0]
        private.write_text("[[Notes/First]]", encoding="utf-8")
        state, raw = state_store.write_domain(self.root, "preference", private.stem, "members",
                                              [{"path": "Notes/First.md"}])
        before = private.read_bytes()
        self.assertEqual(list(state_store.iter_state_files(self.root)), [])
        self.assertIn(("preference", state), state_store.iter_state_files(self.root, "preference"))
        for dry_run in (True, False):
            result = vault.rename_record(self.root, note["id"], note["revision"], "Second", dry_run=dry_run)
            self.assertEqual(result["updatedLinks"], [])
            self.assertEqual((private.read_bytes(), state.read_bytes()), (before, raw))
        self.assertTrue((self.root / "Notes/Second.md").exists())

    def test_check_reports_orphans_without_leaking_names_or_content(self) -> None:
        import uuid

        # Legacy P5 file emits non-fatal glossary.legacy_p5 warning without failing vault_check
        legacy_path = self.paths[0]
        legacy_path.parent.mkdir(parents=True)
        legacy_path.write_text(MARKER, encoding="utf-8")
        legacy_res = vault.check_vault(self.root)
        self.assertEqual(legacy_res["status"], "ok")
        self.assertIn("glossary.legacy_p5", {w["code"] for w in legacy_res.get("warnings", [])})
        self.assertNotIn(MARKER, repr(legacy_res))

        # Unpaired/corrupt Glossary v2 card & state report personalization.glossary.* without leaking names or content
        term_id = str(uuid.uuid4())
        gl_card = self.root / f"Settings/Glossary/{term_id}.md"
        gl_card.parent.mkdir(parents=True, exist_ok=True)
        gl_card.write_text(
            f'---\ntype: "glossary_term"\nschema_version: 2\nid: "{term_id}"\nterm: "{MARKER}"\n'
            f'aliases: []\nscope: "vault"\n---\n# {MARKER}\n\nСекретное описание {MARKER}\n',
            encoding="utf-8",
        )
        for state_present in (False, True):
            if state_present:
                gl_ctrl = self.root / "Settings/State/preferences/glossary/control.json"
                gl_ctrl.parent.mkdir(parents=True, exist_ok=True)
                gl_ctrl.write_text(json.dumps({"unexpected": MARKER}), encoding="utf-8")
            result = vault.check_vault(self.root)
            issues = result["issues"]["items"]
            self.assertTrue(any(row["code"].startswith("personalization.glossary.") for row in issues), result)
            self.assertNotIn(MARKER, repr(result))
            self.assertNotIn(term_id, repr(result))
            self.assertFalse(any(row["code"] == "state.orphan" for row in issues))

    def test_pending_generation_hides_a_partial_forget_until_recovery(self) -> None:
        path = self.paths[0]
        path.parent.mkdir(parents=True)
        path.write_bytes(b"approved")
        state, raw = state_store.write_domain(self.root, "preference", path.stem, "value", MARKER)
        control, old = state_store.write_domain(self.root, "preference", "control", "generation", 1)
        new = state_store.serialize("preference", "control", {"generation": 2})
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        rev = state_store.effective_revision(self.root, "preference", path.stem, digest)
        self.assertNotEqual(rev, digest)
        self.assertNotEqual(rev, state_store.effective_revision(self.root, "preference", path.stem, digest,
                                                                state_bytes=raw + b"\n"))
        changes = [(path, b"approved", None), (state, raw, None, path), (control, old, new)]

        def interrupted(target: Path, before: bytes | None, after: bytes) -> None:
            if target == control:
                raise OSError("power failure before publishing control")
            fs_ops.replace_bytes(target, before, after)

        with storage.write_lock(self.root), patch.object(storage, "replace_bytes", interrupted):
            # Leave the journal as if the writer had exited before its exception handler ran.
            with patch.object(fs_ops, "recover_files"), self.assertRaises(OSError):
                storage.publish_transaction(self.root, changes)
        self.assertFalse(path.exists())
        self.assertFalse(state.exists())
        pending = storage.tx_journal(self.root).read_bytes()
        with storage.vault_lock(self.root, write=False):
            versions = storage.previous_versions(self.root)
            self.assertEqual(list(storage.visible_paths([], versions, [path.parent])), [path])
            self.assertEqual(storage.read_version(path, versions), b"approved")
            self.assertEqual(state_store.read_bytes(self.root, "preference", path.stem), raw)
            self.assertEqual(storage.read_version(control, versions), old)
        self.assertEqual(storage.tx_journal(self.root).read_bytes(), pending)
        with storage.write_lock(self.root):
            self.assertEqual((path.read_bytes(), state.read_bytes(), control.read_bytes()), (b"approved", raw, old))
            storage.publish_transaction(self.root, changes)
        self.assertFalse(path.exists())
        self.assertFalse(state.exists())
        self.assertFalse(storage.tx_journal(self.root).exists())
        self.assertEqual(control.read_bytes(), new)

    def test_people_lookup_reads_headers_only_never_body_or_broken_card_cs38(self) -> None:
        teams = people_api.Teams(self.root)
        person = teams.create_person("Иван Петров", request_id="iso-p1")
        team = teams.create("Команда Альфа", request_id="iso-t1")
        proj_id = storage.read_record(storage.create(self.root, "project", "Проект Х"))["id"]
        person_md = self.root / person["path"]
        obs_marker = "OBS_SECRET_BODY_CS38_9941"
        person_md.write_text(
            person_md.read_text(encoding="utf-8") + f"\n## Личные наблюдения\n\n- 2026-05-01: {obs_marker}\n" + ("x" * 65536) + "\n",
            encoding="utf-8",
        )
        (self.root / "People/Broken.md").write_text("---\ninvalid: [unclosed\n---\n", encoding="utf-8")

        parsed_payloads: list[bytes] = []
        real_parse = storage.parse_record
        real_header = storage.read_header
        header_calls = 0

        def _spy_parse(path: Path, data: bytes, *args: object, **kwargs: object) -> object:
            parsed_payloads.append(data)
            self.assertNotIn(obs_marker.encode("utf-8"), data)
            return real_parse(path, data, *args, **kwargs)  # type: ignore[arg-type]

        def _spy_header(path: Path, *args: object, **kwargs: object) -> bytes:
            nonlocal header_calls
            header_calls += 1
            return real_header(path, *args, **kwargs)  # type: ignore[arg-type]

        with (
            patch.object(storage, "parse_record", side_effect=_spy_parse),
            patch.object(storage, "read_header", side_effect=_spy_header),
            patch.object(storage, "read_version", side_effect=AssertionError("read_version must not read non-pending People/*.md")),
        ):
            p_res = people_api.resolve_context_target(self.root, "person", person["id"])
            t_res = people_api.resolve_context_target(self.root, "team", team["id"])
            miss_res = people_api.resolve_context_target(self.root, "person", proj_id)
            self.assertEqual((p_res["kind"], p_res["id"]), ("person", person["id"]))  # type: ignore[index]
            self.assertEqual((t_res["kind"], t_res["id"]), ("team", team["id"]))  # type: ignore[index]
            self.assertIsNone(miss_res)
            self.assertGreaterEqual(header_calls, 3)
            self.assertTrue(parsed_payloads)
