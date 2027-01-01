"""CS6.C Chromium CDP end-to-end lifecycle & all-target-views tests (A06-A10, A12, A14)."""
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
from second_brain.personalization import api as p_api
from second_brain.planning.api import Planning
from second_brain.vault import api as vault_api

if __package__:
    from .browser_runner import chromium
    from .context_skills_fixture import build_context_skills_vault
else:
    from browser_runner import chromium
    from context_skills_fixture import build_context_skills_vault


class ContextSkillsLifecycleBrowserTest(unittest.TestCase):
    def test_tri_domain_lifecycle_and_all_target_views(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("Для проверки в браузере нужен Node.js.")
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fx = build_context_skills_vault(Path(tmp.name) / "vault")
        root: Path = fx["root"]

        # 1. Add a `-lab` entry alongside `- mcp: metrics` on Blue (still empty sourceContexts)
        blue_rec = storage.read_record(storage.find_record(root, fx["ids"]["Blue"]))
        blue_body = blue_rec["body"].replace(
            "- mcp: metrics — Метрики задержек и ошибок сервиса Blue.",
            "- mcp: metrics — Метрики задержек и ошибок сервиса Blue.\n* logs-lab — Внешний журнал лаборатории.",
        )
        storage.edit(root, fx["ids"]["Blue"], blue_rec["revision"], {"body": blue_body})

        # 2. Add a task under Q to plan_a so `group/project/<Q>` is an unsaved virtual gantt_group
        planning = Planning(root)
        task_q = planning.create_task("Проверить витрину", project=fx["ids"]["Q"], due="2026-05-19", request_id="cs-task-q-virt")
        planning.add_task(fx["ids"]["plan_a"], task_q["id"])

        # 3. Seed one Glossary proposal so #inbox displays `Словарь` vs `ситуативный навык` side-by-side
        gl_change = {
            "action": "save_term",
            "term": "Release Gate",
            "aliases": ["РГ"],
            "definition": "Контрольная точка готовности перед выкладкой.",
            "scope": "direction",
            "scopeId": fx["ids"]["IT"],
            "origin": "owner_direct",
        }
        gl_prev = p_api.glossary_preview(root, {"audience": "owner", "change": gl_change})
        p_api.glossary_propose(root, {
            "audience": "owner",
            "change": gl_change,
            "revision": gl_prev["revision"],
            "requestId": str(uuid.uuid4()),
        }, channel="cli")

        inbox_before = tuple((root / "Inbox").rglob("*"))
        server, thread = start_background(root, language="ru")
        self.addCleanup(stop_background, server, thread)

        url = owner_url(server.server_port, server.owner.key, "?lang=ru", "#overview")
        fixture = {
            "vaultRoot": str(root),
            "ids": {
                k: fx["ids"][k]
                for k in (
                    "P", "Q", "Home", "Blue", "T", "T_direct", "plan_a", "objective_a", "kr_linked",
                    "report_issue_a", "weekly_review_a", "report_series_a", "report_template_custom",
                    "person_a", "team_a",
                )
            },
            "targets": {k: fx["targets"][k] for k in ("Perf", "Trip", "P", "Q", "Sample")},
            "cli": [sys.executable, "-m", "second_brain", "--vault", str(root), "--json"],
        }
        driver = Path(__file__).resolve().parent / "browser" / "context-skills-lifecycle.mjs"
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
        self.assertEqual(vault_api.context_check(root)["status"], "ok")
        self.assertEqual(tuple((root / "Inbox").rglob("*")), inbox_before)
        self.assertFalse(any(p.is_file() for p in (root / "Inbox").rglob("*")))


if __name__ == "__main__":
    unittest.main()
