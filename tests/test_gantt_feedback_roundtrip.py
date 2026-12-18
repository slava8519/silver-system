"""One owner event in the Gantt inspector, a CLI review, then the other plan's inspector."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from examples.planning_vault import generate
from second_brain.__main__ import command_line, run
from second_brain.interfaces.web.webserver import start_background, stop_background

if __package__:
    from .browser_runner import chromium
else:
    from browser_runner import chromium


class GanttFeedbackRoundtrip(unittest.TestCase):
    def test_owner_event_in_two_plans_and_one_sourced_agent_review(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("Для проверки в браузере нужен Node.js.")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = generate(Path(tmp.name) / "vault")
        parser = command_line()

        def cli(*args: str, data: Any = None) -> dict[str, Any]:
            with patch("sys.stdin", io.StringIO(json.dumps(data, ensure_ascii=False))):
                return run(parser.parse_args(["--vault", str(root), "--json", *args]))

        plans = {p["title"]: p["id"] for p in cli("plan-list")["items"]}
        week, release = plans["План недели"], plans["Запуск Маяка"]
        task, = cli("task-list", "--match", "Проверить восстановление базы")["items"]
        uid, project = task["id"], task["project"]
        for pending in cli("gantt-feedback")["items"]:  # Acknowledge the fixture's initial dates.
            cli("gantt-reviewed", pending["id"], pending["token"])
        self.assertEqual(cli("gantt-feedback")["total"], 0)
        event = "Команда Маяка проверила копию базы. Испытания продолжаются."
        date = "2026-11-23"
        quote = f"{date}. {event}"
        note = cli("create", "note", "Протокол испытаний", "--direction", task["direction"], "--body", quote)
        line = cli("show", note["id"])["body_start"]
        summary = "Испытания продолжаются. • Сделано: копия базы проверена."

        server, thread = start_background(root)
        self.addCleanup(stop_background, server, thread)

        def inspector(plan: str, write: bool) -> None:
            url = f"http://127.0.0.1:{server.server_port}/#plan/{plan}?task={uid}"
            data = {"write": write, "title": task["title"], "event": event, "date": date,
                    "source": f"{note['path']}:{line}"}
            driver = Path(__file__).parent / "browser" / "gantt-feedback-roundtrip.mjs"
            with chromium() as profile, profile.cdp() as port:
                result = subprocess.run([node, str(driver), str(port), url, json.dumps(data)],
                                        check=False, capture_output=True, text=True, timeout=40)
            if result.returncode == 77:
                self.skipTest("Нужен Node.js со встроенным WebSocket.")
            self.assertEqual(result.returncode, 0, result.stderr)

        inspector(week, write=True)
        pending, = cli("gantt-feedback")["items"]
        self.assertEqual((pending["id"], pending["manualEntries"], pending["firstReview"]), (uid, 1, False))
        row = cli("gantt-row", uid, "--manual")
        self.assertEqual(cli("task-history", uid, "--field", "due", "--limit", "5")["total"], 0)
        self.assertEqual(cli("task-dependency", uid)["predecessorsTotal"], 0)
        self.assertEqual(cli("task-dependency", uid, "--history")["total"], 0)
        entry, = row["latest"]
        self.assertEqual((entry["author"], entry["date"], entry["text"]), ("manual", date, event))
        source, = entry["sources"]
        number = str(source["line"])
        self.assertEqual(cli("read", source["path"], number, number)["text"], quote)
        self.assertEqual((source["id"], source["quote"]), (note["id"], quote))
        for plan in (week, release):
            self.assertEqual(cli("plan-show", plan, "--task", uid)["status"], "active")
            self.assertEqual(cli("gantt-feedback", "--plan", plan)["items"], [pending])
            shared, = cli("gantt-row", plan, "--plan", plan, "--kind", "plan", "--work-events")["items"]
            self.assertEqual((shared["id"], shared["taskId"], shared["text"]), (entry["id"], uid, event))

        # The protocol explicitly names the project. It gives no new deadline, forecast or completion.
        cli("gantt-edit", data={"id": uid, "revision": row["revision"], "field": "brief",
                                "text": summary, "sources": [{k: source[k] for k in ("path", "line", "quote")}]})
        cli("project-update", project, "--revision", cli("project-updates", project)["revision"],
            "--field", "event", "--date", date, "--text", event, "--source", source["path"],
            "--line", number, "--quote", source["quote"])
        saved, = cli("project-updates", project)["events"]
        self.assertEqual((saved["text"], saved["author"], saved["sources"][0]["id"]), (event, "ai", note["id"]))
        self.assertTrue(cli("gantt-reviewed", uid, pending["token"])["changed"])
        self.assertFalse(cli("gantt-reviewed", uid, pending["token"])["changed"])
        self.assertEqual(cli("gantt-feedback")["total"], 0)
        current = cli("gantt-row", uid)
        self.assertEqual(current["latest"], [entry])
        self.assertEqual(current["brief"]["sources"][0]["id"], note["id"])
        self.assertEqual((current["brief"]["text"], current["brief"]["author"]), (summary, "ai"))
        self.assertEqual((current["due"], current["forecast"], current["completed"]), (task["due"], None, None))
        inspector(release, write=False)
        self.assertEqual(cli("gantt-feedback")["total"], 0)
