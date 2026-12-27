"""Chromium CDP end-to-end tests for Glossary v2 UI (RU + EN, 320px + desktop, keyboard, CLI sync, remediation)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import uuid

from second_brain.core import storage
from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.interfaces.web.work_control import owner_url
from second_brain.personalization import api as personalization_api
from second_brain.vault import api as vault_api

if __package__:
    from .browser_runner import chromium
else:
    from browser_runner import chromium


def _run_driver(driver: Path, url: str, fixture: dict[str, object]) -> None:
    node = shutil.which("node")
    assert node is not None
    with chromium() as profile, profile.cdp() as port_file:
        result = subprocess.run(
            [node, str(driver), str(port_file), url, json.dumps(fixture, ensure_ascii=False)],
            check=False,
            cwd=driver.parents[2],
            capture_output=True,
            text=True,
            timeout=120,
            encoding="utf-8",
        )
    if result.returncode == 77:
        raise unittest.SkipTest("Нужен Node.js со встроенным WebSocket.")
    if result.returncode != 0:
        raise AssertionError(result.stderr or result.stdout)


class GlossaryBrowserTests(unittest.TestCase):
    def test_glossary_ui_lifecycle_ru_en_mobile_and_cli_parity(self) -> None:
        if not shutil.which("node"):
            self.skipTest("Для проверки в браузере нужен Node.js.")
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = storage.initialize(Path(tmp.name) / "GlossaryVault")

        d_it = storage.read_record(storage.create(root, "direction", "ИТ-проекты"))["id"]
        d_life = storage.read_record(storage.create(root, "direction", "Личное"))["id"]
        d_perf = storage.read_record(storage.create(root, "direction", "Парфюмерия"))["id"]
        storage.create(root, "project", "Выкладка", direction=d_it)

        legacy_dir = root / "Settings" / "Preferences"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        (legacy_dir / "legacy-note.md").write_text("---\ntype: preference\nschema_version: 1\n---\nLegacy.\n", encoding="utf-8")

        server, thread = start_background(root, language="ru")
        self.addCleanup(stop_background, server, thread)

        url = owner_url(server.server_port, server.owner.key, "?lang=ru", "#personalization")
        fixture = {
            "suite": "lifecycle",
            "vaultRoot": str(root),
            "dirs": {"it": d_it, "life": d_life, "perf": d_perf},
            "cli": [sys.executable, "-m", "second_brain", "--vault", str(root), "--json"],
        }
        _run_driver(Path(__file__).resolve().parent / "browser" / "glossary.mjs", url, fixture)

        chk = vault_api.glossary_check(root)
        self.assertEqual(chk["status"], "ok")
        self.assertEqual(chk["counts"], {"active": 2, "proposed": 0, "archived": 1})
        self.assertEqual(chk["legacyP5Count"], 1)

    def test_glossary_ui_remediation_e2e(self) -> None:
        if not shutil.which("node"):
            self.skipTest("Для проверки в браузере нужен Node.js.")
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = storage.initialize(Path(tmp.name) / "GlossaryRemediationVault")

        d_it = storage.read_record(storage.create(root, "direction", "ИТ-проекты"))["id"]
        d_life = storage.read_record(storage.create(root, "direction", "Личное"))["id"]
        d_perf = storage.read_record(storage.create(root, "direction", "Парфюмерия"))["id"]
        storage.create(root, "project", "Выкладка", direction=d_it)

        # Seed 1 active term ("Release Gate") + 2 directional candidates + 1 Context Skill proposal
        rev0 = vault_api.glossary_owner_view(root)["revision"]
        rg_res = vault_api.glossary_owner_apply(root, {
            "action": "save",
            "term": "Release Gate",
            "aliases": ["РГ"],
            "definition": "Контрольная точка перед выкладкой.",
            "scope": "vault",
        }, rev0)
        rg_id = rg_res["id"]

        for term, dir_id, question in [
            ("Канарейка", d_it, "Процентный релиз или стенд?"),
            ("МаленькийГейт", d_life, "Личный или общий?"),
        ]:
            prev = vault_api.glossary_preview(root, {
                "audience": "owner",
                "change": {"action": "save_term", "term": term, "aliases": [], "definition": "", "question": question, "scope": "direction", "scopeId": dir_id},
            })
            vault_api.glossary_propose(root, {
                "audience": "owner",
                "revision": prev["revision"],
                "requestId": str(uuid.uuid4()),
                "change": {"action": "save_term", "term": term, "aliases": [], "definition": "", "question": question, "scope": "direction", "scopeId": dir_id},
            })

        with storage.write_lock(root):
            c_book = personalization_api.load_context_book(root)
            chg = {"action": "save_skill", "skill": {"title": "Методика проверки", "body": "Проверять источники."}}
            c_prev = personalization_api.context_preview_proposal(c_book, change=chg)
            personalization_api.context_propose_change(c_book, change=chg, revision=c_prev["revision"], request_id=str(uuid.uuid4()))
            c_book.publish()

        server, thread = start_background(root, language="ru")
        self.addCleanup(stop_background, server, thread)

        url = owner_url(server.server_port, server.owner.key, "?lang=ru", "#personalization")
        fixture = {
            "suite": "remediation",
            "vaultRoot": str(root),
            "rgId": rg_id,
            "dirs": {"it": d_it, "life": d_life, "perf": d_perf},
            "cli": [sys.executable, "-m", "second_brain", "--vault", str(root), "--json"],
        }
        _run_driver(Path(__file__).resolve().parent / "browser" / "glossary.mjs", url, fixture)


if __name__ == "__main__":
    unittest.main()
