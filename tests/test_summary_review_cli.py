"""Compare a vault-wide refresh with a scoped review of existing and incoming evidence."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from examples import gantt_vault
from second_brain.__main__ import command_line, run
from second_brain.projects.api import write_update


class SummaryReviewCLI(unittest.TestCase):
    def cli(self, *args: str, data: Any = None) -> dict[str, Any]:
        request = self.parser.parse_args(["--vault", str(self.root), "--json", *args])
        raw = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(raw.encode("utf-8")))):
            return run(request)

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = gantt_vault.generate(Path(tmp.name) / "vault", with_project_updates=True)
        self.parser = command_line()
        projects = {p["title"]: p for p in self.cli("list", "--type", "project")["items"]}
        project = projects["Переезд базы заказов"]
        self.mayak = project["id"]
        self.orbit = projects["Запуск кабинета поддержки"]["id"]
        self.cedar = projects["Выпуск кедровой серии"]["id"]
        self.home = self.cli("list", "--type", "direction", "--match", "Личное")["items"][0]["id"]
        # Simulate the owner's earlier dashboard edits, before the agent sees the cards.
        for uid, text in ((self.home, "Запасной ключ хранится в синем чехле."),
                          (self.cedar, "Для выпуска выбрана только проба А.")):
            write_update(self.root, uid, field="brief", text=text, actor="manual",
                         revision=self.cli("show", uid, "--brief")["revision"])
        self.event = "На стенде проверили восстановление базы «Маяка». Порядок отката оставили прежним."
        quote = "2026-11-27. " + self.event
        note = self.cli("create", "note", "Акт проверки", "--body", quote, "--direction", project["direction"])
        hit, = self.cli("search", quote, "--brief", "--limit", "1")["items"]
        self.cli("project-update", self.mayak, "--revision", self.cli("show", self.mayak, "--brief")["revision"],
                 "--field", "event", "--text", self.event, "--date", "2026-11-27",
                 "--source", note["path"], "--line", str(hit["start"]), "--quote", quote)
        incoming = ("2026-11-27. Перед поездкой проверили запасной ключ в синем чехле.\n"
                    "2026-11-27. Для выпуска кедровой серии утверждена только проба Б.")
        self.path = self.cli("inbox-text", "--title", "Сверка записей", "--request-id", "summary-review",
                             data=incoming)["path"]

    def test_limit_on_refresh_only_pages_issues_and_does_not_process_new_inbox(self) -> None:
        self.cli("update", self.orbit, "--revision", self.cli("show", self.orbit, "--brief")["revision"],
                 "--status", "active")
        result = self.cli("refresh-all", "--limit", "1")
        self.assertGreater(result["changedCards"], 1)
        self.assertEqual(self.cli("project-updates", self.mayak)["brief"]["text"], self.event)
        self.assertEqual(self.cli("project-updates", self.orbit)["brief"]["text"], "Статус — active")
        self.assertTrue(self.cli("project-updates", self.cedar)["brief"]["manual"])
        self.assertEqual(self.cli("inbox-new")["items"][0]["path"], self.path)
        self.assertEqual(self.cli("inbox-triage")["total"], 0)
        self.assertEqual(self.cli("refresh-all")["changedCards"], 0)

    def test_only_one_new_line_needs_owner_review(self) -> None:
        other = self.cli("show", self.orbit, "--brief")
        rules = {r["direction"]: r for r in self.cli("inbox-rules")["items"]}
        project, home, cedar = (self.cli("project-updates", uid, "--limit", "3")
                                for uid in (self.mayak, self.home, self.cedar))
        old, latest = project["brief"], project["events"][0]
        self.assertFalse(old["manual"])
        self.assertLess(old["date"], latest["date"])
        self.assertIn("нужно проверить", old["text"])
        sources = [entry["sources"][0] for entry in (old, latest)]
        excerpts = self.cli("read-batch", data=[{"path": s["path"], "start": s["line"], "end": s["line"]}
                                                for s in sources])
        self.assertEqual([x["text"] for x in excerpts["items"]], [s["quote"] for s in sources])
        source = sources[1]
        change = ("project-update", self.mayak, "--revision", project["revision"], "--field", "brief",
                  "--text", latest["text"], "--source", source["path"], "--line", str(source["line"]),
                  "--quote", source["quote"])
        saved = self.cli(*change)
        self.assertEqual((saved["brief"]["author"], saved["brief"]["text"]), ("ai", self.event))
        self.assertEqual(saved["brief"]["sources"], [source])
        self.assertEqual(saved["total"], project["total"])
        self.assertNotEqual(saved["revision"], project["revision"])

        self.assertTrue(home["brief"]["manual"] and cedar["brief"]["manual"])
        page = self.cli("inbox-read", self.path)
        known, conflict = page["lines"]
        question = "В «Коротко» выбрана только проба А, в этой строке только Б. Какую пробу выпускаем?"
        plan = {"path": self.path, "revision": page["revision"], "actions": [
            {"kind": "direction_event", "direction": self.home, "expected_revision": home["revision"],
             "rule_revision": rules[self.home]["revision"], "date": "2026-11-27",
             "line": known["n"], "quote": known["text"]},
            {"kind": "triage", "line": conflict["n"], "quote": conflict["text"], "reason": question},
        ]}
        receipt = self.cli("inbox-apply", data=plan)
        self.assertEqual(receipt["check"]["status"], "ok")
        self.assertEqual(self.cli(*change)["revision"], saved["revision"])
        self.assertEqual(self.cli("inbox-apply", data=plan)["triage"], receipt["triage"])
        item, = self.cli("inbox-triage")["items"]
        self.assertEqual((item["status"], item["line"], item["reason"], item["quote"], item["source_path"]),
                         ("open", 2, question, conflict["text"], receipt["source"]["path"]))
        current = self.cli("project-updates", self.home, "--limit", "1")
        self.assertEqual(current["brief"], home["brief"])
        self.assertEqual(current["total"], 1)
        self.assertEqual(current["events"][0]["sources"][0]["quote"], known["text"])
        self.assertEqual(self.cli("project-updates", self.cedar)["revision"], cedar["revision"])
        self.assertEqual(self.cli("show", self.orbit, "--brief"), other)
        self.assertEqual(self.cli("check", "--links")["status"], "ok")
