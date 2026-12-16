"""Tests for Wave 4 transactional org_sync (upsert, full, namesakes, transfers, preservation)."""

import json
import os
from pathlib import Path
from unittest.mock import patch
import tempfile
import unittest

from second_brain import mcp_server
from second_brain.core import storage
from second_brain.__main__ import command_line, run as run_cli
from second_brain.inbox.api import Inbox
from second_brain.people import org_graph, org_sync
from second_brain.people.api import People, Teams
from second_brain.vault.api import check_vault


class OrgSyncTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = storage.initialize(Path(self._tmp.name) / "Vault")
        self.teams = Teams(self.root)
        self.people = People(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_unit_path_autocreation_directory_placement_and_preservation(self):
        direction = storage.read_record(storage.create(self.root, "direction", "НТ"))
        # Existing close-circle card in root People/ with shared facts, personal observations, and manual PerfRew notes.
        owner = self.teams.create_person("Вячеслав Андреев", request_id="owner-root", placement="root")
        (self.root / "Inbox/perf.md").write_text(
            "Вячеслав отвечает за стресс-тестирование.\nЛичное: готовится к пересмотру грейда.\n",
            encoding="utf-8",
        )
        inbox = Inbox(self.root)
        prev = inbox.preview("Inbox/perf.md")
        inbox.process({
            "path": "Inbox/perf.md",
            "revision": prev["revision"],
            "person": {"id": owner["id"]},
            "facts": [
                {"kind": "role", "text": "Вячеслав отвечает за стресс-тестирование.", "visibility": "shared", "line": 1, "direction": direction["id"]},
                {"kind": "observation", "text": "Личное: готовится к пересмотру грейда.", "visibility": "personal", "line": 2, "direction": direction["id"]},
            ],
        })
        owner_path = self.root / owner["path"]
        owner_path.write_text(
            owner_path.read_text(encoding="utf-8") + "\n## PerfRew 2026\n\n- Сильный вклад в платформу.\n",
            encoding="utf-8",
        )
        before_files = sorted(p.relative_to(self.root).as_posix() for p in (self.root / "People").rglob("*.md"))

        payload = {
            "units": [
                {
                    "unit_path": "X5 Digital / Технологии / Направление тестирования / Команда НТ",
                    "group_kind": "team",
                    "summary": "Нагрузочное тестирование и платформа анализа",
                    "aliases": ["perfQA"],
                    "external_id": "unit-perfqa",
                },
                {
                    "unit_path": "X5 Digital / Технологии / Отдел БД",
                    "group_kind": "department",
                    "summary": "Кластеры PostgreSQL и MongoDB",
                    "external_id": "unit-dba",
                },
            ],
            "people": [
                {
                    "name": "Евгений Данилов",
                    "role": "Head of QA",
                    "lead_of": ["X5 Digital / Технологии / Направление тестирования"],
                    "external_id": "emp-danilov",
                },
                {
                    "name": "Вячеслав Андреев",
                    "role": "Руководитель НТ",
                    "focus": "Платформа НТ и высокий сезон",
                    "contacts": {"telegram": "@slava_nt"},
                    "lead_of": ["unit-perfqa"],
                    "external_id": "emp-andreev",
                },
                {
                    "name": "Павел Смирнов",
                    "role": "Инженер НТ",
                    "focus": "Генератор отчётов",
                    "units": ["unit-perfqa"],
                    "external_id": "emp-smirnov",
                },
                {
                    "name": "Ольга Орлова",
                    "role": "DBA Lead",
                    "lead_of": ["unit-dba"],
                    "units": ["unit-dba"],
                    "external_id": "emp-orlova",
                },
            ],
        }

        # Phase 1: dry_run=True touches zero files.
        preview = org_sync.org_sync(self.root, units=payload["units"], people_items=payload["people"], dry_run=True)
        self.assertTrue(preview["dryRun"])
        self.assertEqual(preview["summary"]["createUnits"], 5)  # X5 Digital, Технологии, Направление, Команда НТ, Отдел БД
        self.assertEqual(preview["summary"]["createPeople"], 3)  # Данилов, Смирнов, Орлова
        self.assertEqual(preview["summary"]["updatePeople"], 1)  # Вячеслав
        self.assertEqual(preview["ambiguous"], [])
        self.assertEqual(preview["cycles"], [])
        after_dry = sorted(p.relative_to(self.root).as_posix() for p in (self.root / "People").rglob("*.md"))
        self.assertEqual(before_files, after_dry)

        # Wrong plan_hash rejected.
        with self.assertRaises(storage.ConflictError):
            org_sync.org_sync(
                self.root, units=payload["units"], people_items=payload["people"],
                dry_run=False, plan_hash="0" * 64,
            )

        # Phase 2: apply atomically.
        applied = org_sync.org_sync(
            self.root, units=payload["units"], people_items=payload["people"],
            dry_run=False, plan_hash=preview["planHash"],
        )
        self.assertFalse(applied["dryRun"])
        self.assertGreater(applied["summary"]["appliedFiles"], 0)

        # Owner stayed in root People/ (NOT moved to People/Directory/), while new colleagues went to People/Directory/.
        owner_after = self.people.detail(owner["id"], personal=True)
        self.assertEqual(owner_after["path"], owner["path"])
        self.assertEqual(owner_after["placement"], "root")
        self.assertEqual(owner_after["role"], "Руководитель НТ")
        self.assertEqual(owner_after["contacts"], {"telegram": "@slava_nt"})
        self.assertEqual(len(owner_after["facts"]), 2)
        owner_md = owner_path.read_text(encoding="utf-8")
        self.assertIn("## Общие факты", owner_md)
        self.assertIn("## Личные наблюдения", owner_md)
        self.assertIn("Личное: готовится к пересмотру грейда.", owner_md)
        self.assertIn("## PerfRew 2026\n\n- Сильный вклад в платформу.", owner_md)

        pavel = org_graph.list_people(self.root, match="Павел Смирнов")["items"][0]
        self.assertEqual(pavel["placement"], "directory")
        self.assertTrue(pavel["path"].startswith("People/Directory/"))
        pavel_md = (self.root / pavel["path"]).read_text(encoding="utf-8")
        self.assertNotIn("## Личные наблюдения", pavel_md)
        self.assertNotIn("PerfRew", pavel_md)

        # Repeat org_sync is 100% idempotent (0 writes).
        repeat = org_sync.org_sync(self.root, units=payload["units"], people_items=payload["people"], dry_run=True)
        self.assertEqual(repeat["summary"]["createUnits"], 0)
        self.assertEqual(repeat["summary"]["updateUnits"], 0)
        self.assertEqual(repeat["summary"]["createPeople"], 0)
        self.assertEqual(repeat["summary"]["updatePeople"], 0)
        self.assertEqual(check_vault(self.root)["status"], "ok")

        # Department transfer without moving person's file + mode="full" marks departed employee inactive without deleting file.
        pavel_path_before = pavel["path"]
        full_payload = {
            "units": payload["units"],
            "people": [
                payload["people"][0],  # Евгений
                payload["people"][1],  # Вячеслав
                {**payload["people"][2], "units": ["unit-dba"]},  # Павел moved from perfQA -> DBA
                # Ольга omitted -> marked inactive in full mode, file preserved!
            ],
        }
        full_prev = org_sync.org_sync(
            self.root, units=full_payload["units"], people_items=full_payload["people"],
            mode="full", dry_run=True,
        )
        self.assertEqual(len(full_prev["moveMemberships"]), 1)
        self.assertEqual(full_prev["moveMemberships"][0]["personId"], pavel["id"])
        self.assertEqual(len(full_prev["markInactive"]), 1)
        self.assertEqual(full_prev["markInactive"][0]["name"], "Ольга Орлова")
        org_sync.org_sync(
            self.root, units=full_payload["units"], people_items=full_payload["people"],
            mode="full", dry_run=False, plan_hash=full_prev["planHash"],
        )

        # Pavel kept the exact same file path; membership moved to Отдел БД.
        pavel_after = self.people.detail(pavel["id"])
        self.assertEqual(pavel_after["path"], pavel_path_before)
        pavel_chain = org_graph.org_chain(self.root, pavel["id"])
        self.assertEqual([u["name"] for u in pavel_chain["units"]], ["Отдел БД"])

        # Olga's file still exists on disk with status: inactive.
        olga = org_graph.list_people(self.root, match="Ольга Орлова", status="all")["items"][0]
        self.assertEqual(olga["status"], "inactive")
        self.assertTrue((self.root / olga["path"]).is_file())
        # Active unit Отдел БД has inactive lead Olga -> soft warning in vault_check, status stays "ok"!
        chk = check_vault(self.root)
        self.assertEqual(chk["status"], "ok")
        self.assertTrue(any(w["code"] == "org.inactive_lead" for w in chk.get("warnings", [])))

    def test_namesakes_ambiguous_blocks_apply_until_disambiguated(self):
        self.teams.create_person("Иван Иванов", request_id="ii-1", placement="directory", role="Backend")
        self.teams.create_person("Иван Иванов", request_id="ii-2", placement="directory", role="Frontend")
        prev = org_sync.org_sync(
            self.root,
            people_items=[{"name": "Иван Иванов", "role": "Staff Engineer"}],
            dry_run=True,
        )
        self.assertEqual(len(prev["ambiguous"]), 1)
        self.assertEqual(prev["ambiguous"][0]["reason"], "namesake_ambiguous")
        self.assertEqual(len(prev["ambiguous"][0]["candidates"]), 2)
        with self.assertRaisesRegex(ValueError, "тёзки"):
            org_sync.org_sync(
                self.root,
                people_items=[{"name": "Иван Иванов", "role": "Staff Engineer"}],
                dry_run=False,
                plan_hash=prev["planHash"],
            )

    def test_cycle_detection_blocks_apply(self):
        a = self.teams.create("Отдел A", request_id="ua", external_id="ua")
        b = self.teams.create("Отдел B", request_id="ub", parent=a["id"], external_id="ub")
        prev = org_sync.org_sync(
            self.root,
            units=[{"name": "Отдел A", "external_id": "ua", "parent_path_or_id": b["id"]}],
            dry_run=True,
        )
        self.assertGreaterEqual(len(prev["cycles"]), 1)
        with self.assertRaisesRegex(ValueError, "цикл"):
            org_sync.org_sync(
                self.root,
                units=[{"name": "Отдел A", "external_id": "ua", "parent_path_or_id": b["id"]}],
                dry_run=False,
                plan_hash=prev["planHash"],
            )

    def test_payload_path_mcp_and_cli_org_sync(self):
        payload_file = Path(self._tmp.name) / "org_batch.json"
        scope = patch.dict(os.environ, SECOND_BRAIN_IMPORT_DIR=str(self.root.parent))
        scope.start()
        self.addCleanup(scope.stop)
        payload_file.write_text(json.dumps({
            "mode": "upsert",
            "default_placement": "directory",
            "units": [{"unit_path": "Acme / R&D", "group_kind": "division", "summary": "Research"}],
            "people": [{"name": "Максим Волков", "role": "VP R&D", "lead_of": ["Acme / R&D"], "external_id": "v1"}],
        }, ensure_ascii=False), encoding="utf-8")

        # MCP people_read rejects org_sync; people_manage supports payload_path dry_run -> apply.
        srv = mcp_server.SecondBrainMCPServer(self.root)
        try:
            self.assertTrue(srv.call_tool("people_read", {"action": "org_sync", "payload_path": str(payload_file)})["isError"])
            prev = srv.call_tool("people_manage", {"action": "org_sync", "payload_path": str(payload_file), "dry_run": True})
            self.assertFalse(prev["isError"], prev)
            plan_hash = prev["structuredContent"]["planHash"]
            # Apply via CLI org-sync --payload-path --apply PLAN_HASH.
            parser = command_line()
            res = run_cli(parser.parse_args([
                "--vault", str(self.root), "org-sync", "--payload-path", str(payload_file), "--apply", plan_hash,
            ]))
            self.assertFalse(res["dryRun"])
            self.assertEqual(res["summary"]["createUnits"], 2)
            self.assertEqual(res["summary"]["createPeople"], 1)
        finally:
            srv.close()
        self.assertEqual(check_vault(self.root)["status"], "ok")


if __name__ == "__main__":
    unittest.main()
