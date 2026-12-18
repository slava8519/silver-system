"""Follow a meeting from Inbox to summaries and independently cited forecasts."""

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
from second_brain.planning.api import Schedule


class MeetingFollowupCLI(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = gantt_vault.generate(Path(directory.name) / "Vault").resolve()
        self.parser = command_line()

    def cli(self, *args: str, data: Any = None) -> dict[str, Any]:
        request = self.parser.parse_args(["--vault", str(self.root), "--json", *args])
        raw = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(raw.encode("utf-8")))):
            return run(request)

    def test_one_shared_decision_and_three_independent_forecasts(self) -> None:
        header = "Встреча 24 ноября 2026 года."
        facts = (
            ("Маяк и Орбита согласовали общий стенд для проверки восстановления базы и входа по одноразовой ссылке.",
             "Прогноз проверки восстановления базы — 28 ноября 2026 года.", "2026-11-28"),
            ("Дорожный набор решено забрать в магазине.", "Прогноз получения набора — 27 ноября 2026 года.", "2026-11-27"),
            ("Кедровая серия. Решили сравнить кедровые пробы на блоттерах в лаборатории.",
             "Прогноз сравнения проб — 25 ноября 2026 года.", "2026-11-25"),
        )
        lines = [header, *(f"{fact} {quote}" for fact, quote, _ in facts)]
        item = self.cli("inbox-text", "--title", "Протокол", "--request-id", "meeting-test", data="\n".join(lines))
        page = self.cli("inbox-read", item["path"])
        rules = {r["direction"]: r["revision"] for r in self.cli("inbox-rules")["items"]}
        titles = ["Проверить восстановление базы", "Проверить вход по одноразовой ссылке",
                  "Забрать дорожный набор", "Сравнить кедровые пробы"]
        summaries = ["Для восстановления базы согласован общий стенд.", "Вход по одноразовой ссылке проверим на общем стенде.",
                     "Набор забираем в магазине.", "Пробы сравниваем на блоттерах в лаборатории."]
        tasks = [self.cli("task-list", "--match", title)["items"][0] for title in titles]
        cards = [self.cli("gantt-row", t["id"]) for t in tasks]
        parents = [self.cli("show", t["project"] or t["direction"], "--brief") for t in tasks]
        actions = [{"kind": "context", "line": 1, "quote": header}]
        # One IT decision concerns two projects. Only the first task received a forecast.
        groups = ((0, 1), (2,), (3,))
        for line, group in enumerate(groups, 2):
            first = group[0]
            task, parent = tasks[first], parents[first]
            previous, = self.cli("task-history", task["id"], "--field", "forecast", "--limit", "1")["items"]
            self.assertEqual((previous["after"], previous["actor"], previous["ownerConfirmed"]),
                             (task["forecast"], "ai", False))
            targets = [{"kind": "task", "id": cards[i]["id"], "revision": cards[i]["revision"],
                        "text": summaries[i], "summary": summaries[i]} for i in group]
            if len(group) > 1:
                targets.append({"kind": "project", "id": parents[1]["id"], "revision": parents[1]["revision"],
                                "project_quote": "Орбита", "text": summaries[1], "summary": summaries[1]})
            action = {
                "kind": parent["type"] + "_event", "direction": task["direction"],
                "expected_revision": parent["revision"], "rule_revision": rules[task["direction"]],
                "line": line, "quote": page["lines"][line - 1]["text"], "text": facts[line - 2][0],
                "summary": summaries[first], "targets": targets, "date": "2026-11-24",
                "sources": [{"line": 1, "quote": header}], "date_basis": {"expression": "24 ноября 2026 года", "source": 1},
            }
            if task["project"]:
                action["project"] = task["project"]
            actions.append(action)

        request = {"path": item["path"], "revision": page["revision"], "actions": actions}
        receipt = self.cli("inbox-apply", data=request)
        sync, source = receipt["sync"], receipt["source"]
        self.assertEqual((receipt["triage"], sync["needsReview"], sync["facts"]), ([], 0, 3))
        self.assertEqual(len({entry["factId"] for entry in sync["items"]}), 3)
        original = self.cli("original", source["id"])
        self.assertEqual([row["text"] for row in original["lines"]], lines)
        for line, group in enumerate(groups, 2):
            _fact, quote, forecast = facts[line - 2]
            event, = [e for e in sync["items"] if e["line"] == line]
            self.assertEqual({row["id"] for row in event["items"] if row["summary"] == "updated"},
                             {records[i]["id"] for i in group for records in (cards, parents)})
            for i in group:
                work = self.cli("gantt-row", cards[i]["id"], "--limit", "1")
                self.assertEqual((work["forecast"], work["readiness"]), (cards[i]["forecast"], cards[i]["readiness"]))
                self.assertEqual(work["latestTotal"], cards[i]["latestTotal"] + 1)
                self.assertEqual(work["brief"]["text"], summaries[i])
                self.assertEqual(work["latest"][0]["date"], "2026-11-24")
            change = ("task-schedule", tasks[group[0]]["id"], "--forecast", forecast,
                      "--source", source["path"], "--line", str(line), "--quote", quote)
            preview = self.cli(*change)
            target, = [r for r in event["items"] if r["id"] == tasks[group[0]]["id"]]
            self.assertEqual(preview["taskRevision"], target["revision"])
            apply = (*change, "--apply", preview["revision"])
            saved = self.cli(*apply)
            self.assertEqual((saved["forecast"], saved["plansTotal"]), (forecast, 2))
            self.assertTrue(self.cli(*apply)["replayed"])

        self.assertEqual(receipt, self.cli("inbox-apply", data=request))
        for i, card in enumerate(cards):
            line = (2, 2, 3, 4)[i]
            parent = self.cli("project-updates", parents[i]["id"], "--limit", "1")
            self.assertEqual((parent["total"], parent["brief"]["text"]), (1, summaries[i]))
            work = self.cli("gantt-row", card["id"], "--limit", "1")
            self.assertEqual(work["latestTotal"], card["latestTotal"] + 1)
            for record in (parent["events"][0], parent["brief"], work["latest"][0], work["brief"]):
                ref = record["sources"][0]
                self.assertEqual((record["author"], ref["id"], ref["line"], ref["quote"]),
                                 ("ai", source["id"], line, lines[line - 1]))
            dates = self.cli("task-history", card["id"], "--field", "all", "--limit", "1")["histories"]
            self.assertEqual((dates["due"]["current"], dates["due"]["total"], dates["completed"]["total"]),
                             (card["due"], 0, 0))
            if i == 1:
                self.assertEqual((dates["forecast"]["current"], dates["forecast"]["total"]), (None, 0))
                continue
            self.assertEqual(dates["forecast"]["total"], 2)  # Initial estimate and one update.
            entry, = dates["forecast"]["items"]
            ref, = entry["sources"]
            self.assertEqual((entry["actor"], ref["id"], ref["line"], ref["quote"]),
                             ("ai", source["id"], line, facts[line - 2][1]))
        self.assertEqual(self.cli("inbox-triage")["total"], 0)
        self.assertEqual(self.cli("check", "--links")["status"], "ok")

    def test_conflicting_manual_forecast_only_the_disputed_clause_goes_to_inbox(self) -> None:
        self._check_manual_forecast("2026-11-25", "Уеду 26 ноября, после этого получить не смогу.")

    def test_an_empty_forecast_can_be_an_explicit_owner_decision(self) -> None:
        self._check_manual_forecast(None, "Снять прогноз до письменного подтверждения выдачи.")

    def _check_manual_forecast(self, value: str | None, reason: str) -> None:
        task, = self.cli("task-list", "--match", "Забрать дорожный набор")["items"]
        # Simulate the owner's earlier dashboard decision before the agent reads the meeting.
        schedule = Schedule(self.root)
        options = {"actor": "manual", "reason": reason}
        date = (task["id"], "forecast", value)
        schedule.apply(*date, schedule.preview(*date, **options)["revision"], **options)
        fact = "2026-11-24. Дорожный набор решено забрать в магазине."
        conflict = "Прогноз получения набора — 27 ноября 2026 года."
        item = self.cli("inbox-text", "--title", "Встреча", "--request-id", "kit", data=f"{fact} {conflict}")
        page = self.cli("inbox-read", item["path"])
        rule, = self.cli("inbox-rules", "--direction", task["direction"])["items"]
        card = self.cli("gantt-row", task["id"])
        parent = self.cli("show", task["direction"], "--brief")
        history = ("task-history", task["id"], "--field", "forecast", "--limit", "1")
        before = self.cli(*history)
        last, = before["items"]
        self.assertEqual((last["actor"], last["after"], last["reason"], card["forecast"]),
                         ("manual", value, reason, value))
        summary = "Набор забираем в магазине."
        actions = [
            {"kind": "direction_event", "direction": task["direction"], "rule_revision": rule["revision"],
             "expected_revision": parent["revision"], "line": 1, "quote": fact, "date": "2026-11-24",
             "text": summary, "summary": summary,
             "targets": [{"kind": "task", "id": card["id"], "revision": card["revision"],
                          "text": summary, "summary": summary}]},
            {"kind": "triage", "line": 1, "quote": conflict,
             "reason": f"Прежнее решение — «{reason}» В протоколе ожидается 27 ноября. Какой прогноз оставить?"},
        ]
        saved = self.cli("inbox-apply", data={"path": item["path"], "revision": page["revision"], "actions": actions})
        question, = self.cli("inbox-triage")["items"]
        self.assertEqual((question["quote"], question["source_path"]), (conflict, saved["source"]["path"]))
        self.assertIn(reason, question["reason"])
        # The verified original is evidence, not consent to overrule the owner.
        with self.assertRaisesRegex(ValueError, "ручного прогноза"):
            self.cli("task-schedule", card["id"], "--forecast", "2026-11-27",
                     "--source", saved["source"]["path"], "--line", "1", "--quote", conflict)
        work = self.cli("gantt-row", card["id"])
        self.assertEqual((work["brief"]["text"], work["forecast"], work["due"]), (summary, card["forecast"], task["due"]))
        self.assertEqual(self.cli(*history), before)
