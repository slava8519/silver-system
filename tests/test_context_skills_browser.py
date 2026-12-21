"""CS4.C Chromium CDP end-to-end tests for situational context skills in RU and EN (CS4.3, A14)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.interfaces.web.work_control import owner_url
from second_brain.vault import api as vault_api

if __package__:
    from .browser_runner import chromium
    from .context_skills_fixture import build_context_skills_vault
else:
    from browser_runner import chromium
    from context_skills_fixture import build_context_skills_vault


class ContextSkillsBrowserTest(unittest.TestCase):
    def _run_flow(self, lang: str) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("Для проверки в браузере нужен Node.js.")
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fx = build_context_skills_vault(Path(tmp.name) / "vault")
        root: Path = fx["root"]
        server, thread = start_background(root, language=lang)
        self.addCleanup(stop_background, server, thread)

        url = owner_url(server.server_port, server.owner.key, f"?lang={lang}", f"#record/{fx['ids']['P']}")
        fixture = {
            "lang": lang,
            "vaultRoot": str(root),
            "ids": {"P": fx["ids"]["P"], "Q": fx["ids"]["Q"]},
            "titles": {"P": "Мобильное приложение", "Q": "Витрина заказов"},
            "targets": {"P": fx["targets"]["P"], "Q": fx["targets"]["Q"]},
            "cli": [sys.executable, "-m", "second_brain", "--vault", str(root), "--json"],
        }
        driver = Path(__file__).resolve().parent / "browser" / "context-skills.mjs"
        with chromium() as profile, profile.cdp() as port_file:
            result = subprocess.run(
                [node, str(driver), str(port_file), url, json.dumps(fixture, ensure_ascii=False)],
                check=False,
                cwd=driver.parents[2],
                capture_output=True,
                text=True,
                timeout=90,
                encoding="utf-8",
            )
        if result.returncode == 77:
            self.skipTest("Нужен Node.js со встроенным WebSocket.")
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertEqual(vault_api.context_check(root)["status"], "ok")
        self.assertFalse(any(p.is_file() for p in (root / "Inbox").rglob("*")))

    def test_context_skills_end_to_end_ru_and_en(self) -> None:
        for lang in ("ru", "en"):
            with self.subTest(lang=lang):
                self._run_flow(lang)


if __name__ == "__main__":
    unittest.main()
