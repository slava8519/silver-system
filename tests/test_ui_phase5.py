import http.client
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode

from second_brain.interfaces.web import webserver
from second_brain.core import storage
from second_brain.vault import check_snapshots
from second_brain.inbox.api import Capture
from second_brain.planning.api import Planning
from second_brain.vault.api import check_vault

if __package__:
    from .browser_runner import chromium
else:
    from browser_runner import chromium


class UIPhase5Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "Vault"
        storage.initialize(self.root, language="ru")
        self.area = storage.read_record(storage.create(self.root, "direction", "Дом"))
        self.note = storage.read_record(storage.create(
            self.root,
            "note",
            "Запасной термометр",
            direction=self.area["id"],
            body="Запасной термометр лежит в зелёном ящике на кухне.\n",
        ))
        self.planning = Planning(self.root)
        self.plan = self.planning.create_plan("План недели")
        yesterday = (date.today() - timedelta(days=2)).isoformat()
        soon = (date.today() + timedelta(days=4)).isoformat()
        self.overdue_task = self.planning.create_task_in_plan(
            self.plan["id"], "Проверить датчики", due=yesterday, kind="task"
        )
        self.soon_task = self.planning.create_task_in_plan(
            self.plan["id"], "Собрать комплект", due=soon, kind="milestone"
        )
        Capture(self.root).save_text("Новая заметка во входящих для разбора", "Входящее")

        self.http = webserver.server(self.root, port=0, mode="work")
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 5)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def get(self, path, expected=200, **params):
        url = path + ("?" + urlencode(params) if params else "")
        conn = http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=10)
        try:
            conn.request("GET", url)
            res = conn.getresponse()
            raw = res.read()
            self.assertEqual(res.status, expected, raw.decode("utf-8", errors="replace"))
            return json.loads(raw.decode("utf-8")) if res.getheader("Content-Type", "").startswith("application/json") else raw
        finally:
            conn.close()

    def test_search_and_attention_endpoints_and_static_assets(self):
        empty = self.get("/api/search", q="")
        self.assertEqual(empty["items"], [])

        note_hits = self.get("/api/search", q="термометр")
        self.assertTrue(any(item["id"] == self.note["id"] and item["type"] == "note" for item in note_hits["items"]))

        task_hits = self.get("/api/search", q="датчики")
        task_match = next((item for item in task_hits["items"] if item["id"] == self.overdue_task["id"]), None)
        self.assertIsNotNone(task_match)
        self.assertEqual(task_match["planId"], self.plan["id"])

        rec = self.get("/api/record", id=self.note["id"])
        self.assertEqual(rec["root"], str(self.root))
        self.assertEqual(rec["vaultName"], self.root.name)

        att_before = self.get("/api/overview/attention")
        self.assertEqual(att_before["inboxNew"], 1)
        self.assertEqual(att_before["activePlans"], 1)
        self.assertEqual(att_before["overdueCount"], 1)
        self.assertEqual(att_before["soonCount"], 1)
        self.assertEqual(att_before["upcoming"][0]["id"], self.overdue_task["id"])
        self.assertEqual(att_before["upcoming"][0]["state"], "overdue")
        self.assertIsNone(att_before["lastCheck"])

        checked = check_vault(self.root, snapshot="new")
        latest = check_snapshots.latest(self.root)
        self.assertIsNotNone(latest)
        self.assertEqual(latest["snapshot"], checked["snapshot"])

        att_after = self.get("/api/overview/attention")
        self.assertEqual(att_after["lastCheck"]["snapshot"], checked["snapshot"])
        self.assertEqual(att_after["lastCheck"]["status"], "ok")

        for asset in (
            "/tokens.css", "/base.css", "/theme-init.js", "/shared/theme.js", "/shared/toast.js",
            "/app/command-palette.js", "/overview/overview-attention.js", "/app/sidebar.js", "/app/chrome.css",
            "/app/records.css", "/shared/icons.js", "/shared/mark.svg", "/overview/ridges.svg",
            "/overview/quick-entry.js", "/gateway/gateway.css",
        ):
            body = self.get(asset)
            self.assertGreater(len(body), 50, asset)

    def test_attention_includes_standalone_tasks_and_search_avoids_n_plus_1_plan_walks(self):
        from unittest.mock import patch

        yesterday = (date.today() - timedelta(days=3)).isoformat()
        standalone = self.planning.create_task("Заменить фильтр воды", direction=self.area["id"], due=yesterday)
        project = storage.read_record(storage.create(self.root, "project", "Ремонт", direction=self.area["id"]))
        proj_task = self.planning.create_task("Заказать плитку", project=project["id"], due=yesterday)

        att = self.get("/api/overview/attention")
        self.assertEqual(att["overdueCount"], 3)
        by_id = {item["id"]: item for item in att["upcoming"]}
        self.assertIn(standalone["id"], by_id)
        self.assertIsNone(by_id[standalone["id"]]["planId"])
        self.assertEqual(by_id[standalone["id"]]["directionId"], self.area["id"])
        self.assertEqual(by_id[standalone["id"]]["planTitle"], "Дом")
        self.assertIn(proj_task["id"], by_id)
        self.assertEqual(by_id[proj_task["id"]]["projectId"], project["id"])
        self.assertEqual(by_id[proj_task["id"]]["planTitle"], "Ремонт")

        # Multiple matching tasks in /api/search must scan active plans at most once.
        with patch.object(Planning, "active_memberships", wraps=Planning.active_memberships, autospec=True) as calls:
            res = self.get("/api/search", q="Проверить OR Собрать OR Заменить OR Заказать", limit="12")
            task_hits = [item for item in res["items"] if item["type"] == "task"]
            self.assertGreaterEqual(len(task_hits), 2)
            self.assertEqual(calls.call_count, 1)

    def test_phase5_ui_end_to_end_in_chromium(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Chromium and Node.js are required for browser E2E verification.")
        check_vault(self.root, snapshot="new")
        with chromium() as profile, profile.cdp() as port_file:
            url = f"http://127.0.0.1:{self.http.server_port}/#overview"
            helper = Path(__file__).parent / "browser" / "ui-phase5.mjs"
            result = subprocess.run([node, str(helper), str(port_file), url], capture_output=True, text=True, timeout=45)
            if result.returncode == 77:
                self.skipTest("Node.js WebSocket support is unavailable.")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            report = json.loads(result.stdout)
            self.assertTrue(report["ok"])
            self.assertEqual(self.get("/api/overview/attention")["inboxNew"], 2)

    def test_gantt_present_mode_in_chromium(self):
        from second_brain.okr.api import KeyResults
        from second_brain.planning.api import Gantt

        node = shutil.which("node")
        if not node:
            self.skipTest("Chromium and Node.js are required for browser E2E verification.")
        project = storage.read_record(storage.create(self.root, "project", "Стенд", direction=self.area["id"]))
        start = (date.today() - timedelta(days=5)).isoformat()
        due = (date.today() + timedelta(days=5)).isoformat()
        task = self.planning.create_task_in_plan(
            self.plan["id"], "Проверить режим показа", direction=self.area["id"],
            project=project["id"], due=due,
        )
        detail = Gantt(self.root).edit({
            "id": task["id"], "revision": task["revision"], "field": "start", "actor": "manual", "value": start,
        })
        note_path = storage.create(self.root, "note", "Основание показа", body="Подтверждено стендом.\n")
        note_line = note_path.read_text(encoding="utf-8").splitlines().index("Подтверждено стендом.") + 1
        Gantt(self.root).edit({
            "id": task["id"],
            "revision": detail["revision"],
            "field": "latest",
            "actor": "manual",
            "date": date.today().isoformat(),
            "text": "Проверена поставка",
            "sources": [{"path": note_path.relative_to(self.root).as_posix(), "line": note_line}],
        })
        keys = KeyResults(self.root)
        goal = keys.create_objective("Показать план", plan_id=self.plan["id"], direction=self.area["id"])
        kr = keys.create("Сдать обзор", objective_id=goal["id"], task_ids=[task["id"]])
        payload = json.dumps({"plan": self.plan["id"], "task": task["id"], "kr": kr["id"], "project": project["id"]})
        with chromium() as profile, profile.cdp() as port_file:
            base_url = f"http://127.0.0.1:{self.http.server_port}/"
            helper = Path(__file__).parent / "browser" / "gantt-present.mjs"
            result = subprocess.run([node, str(helper), str(port_file), base_url, payload],
                                    capture_output=True, text=True, timeout=45)
            if result.returncode == 77:
                self.skipTest("Node.js WebSocket support is unavailable.")
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)


if __name__ == "__main__":
    unittest.main()
