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

from second_brain import check_snapshots, storage, webserver
from second_brain.capture import Capture
from second_brain.planning import Planning
from second_brain.vault_check import check_vault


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

        for asset in ("/ui-polish.css", "/theme-init.js", "/theme.js", "/toast.js", "/command-palette.js", "/overview-attention.js"):
            body = self.get(asset)
            self.assertGreater(len(body), 50, asset)

    def test_phase5_ui_end_to_end_in_chromium(self):
        chrome = (shutil.which("chromium") or shutil.which("google-chrome")
                  or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        node = shutil.which("node")
        if not Path(chrome).is_file() or not node:
            self.skipTest("Chromium and Node.js are required for browser E2E verification.")
        check_vault(self.root, snapshot="new")
        with tempfile.TemporaryDirectory() as profile:
            port_file = Path(profile) / "DevToolsActivePort"
            chrome_args = [
                chrome, "--headless", "--disable-gpu", "--no-first-run", "--no-sandbox",
                "--user-data-dir=" + profile, "--remote-debugging-port=0", "about:blank",
            ]
            url = f"http://127.0.0.1:{self.http.server_port}/#overview"
            helper = Path(__file__).parent / "browser" / "ui-phase5.mjs"
            with subprocess.Popen(chrome_args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as browser:
                try:
                    result = subprocess.run([node, str(helper), str(port_file), url], capture_output=True, text=True, timeout=45)
                    if result.returncode == 77:
                        self.skipTest("Node.js WebSocket support is unavailable.")
                    self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                    report = json.loads(result.stdout)
                    self.assertTrue(report["ok"])
                finally:
                    try:
                        browser.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        browser.terminate()
                        try:
                            browser.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            browser.kill()


if __name__ == "__main__":
    unittest.main()
