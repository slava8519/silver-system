"""Chromium CDP end-to-end tests for Glossary v2 UI (RU + EN, 320px + desktop, keyboard, CLI sync)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import storage
from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.interfaces.web.work_control import owner_url
from second_brain.vault import api as vault_api

if __package__:
    from .browser_runner import chromium
else:
    from browser_runner import chromium


class GlossaryBrowserTests(unittest.TestCase):
    def test_glossary_ui_lifecycle_ru_en_mobile_and_cli_parity(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("Для проверки в браузере нужен Node.js.")
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = storage.initialize(Path(tmp.name) / "GlossaryVault")

        d_it = storage.read_record(storage.create(root, "direction", "ИТ-проекты"))["id"]
        d_life = storage.read_record(storage.create(root, "direction", "Личное"))["id"]
        d_perf = storage.read_record(storage.create(root, "direction", "Парфюмерия"))["id"]
        storage.create(root, "project", "Выкладка", direction=d_it)

        # Seed a benign legacy P5 file to verify the non-intrusive legacyP5Count banner in Glossary UI.
        legacy_dir = root / "Settings" / "Preferences"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        (legacy_dir / "legacy-note.md").write_text("---\ntype: preference\nschema_version: 1\n---\nLegacy.\n", encoding="utf-8")

        server, thread = start_background(root, language="ru")
        self.addCleanup(stop_background, server, thread)

        url = owner_url(server.server_port, server.owner.key, "?lang=ru", "#personalization")
        fixture = {
            "vaultRoot": str(root),
            "dirs": {"it": d_it, "life": d_life, "perf": d_perf},
            "cli": [sys.executable, "-m", "second_brain", "--vault", str(root), "--json"],
        }
        driver = Path(__file__).resolve().parent / "browser" / "glossary.mjs"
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
            self.skipTest("Нужен Node.js со встроенным WebSocket.")
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

        chk = vault_api.glossary_check(root)
        self.assertEqual(chk["status"], "ok")
        self.assertEqual(chk["counts"], {"active": 2, "proposed": 0, "archived": 1})
        self.assertEqual(chk["legacyP5Count"], 1)


if __name__ == "__main__":
    unittest.main()
