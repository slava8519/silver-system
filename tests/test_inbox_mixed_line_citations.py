"""Regression tests for mixed-line citations, source_pending vs source_restricted, and target-link errors."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import storage
from second_brain.inbox import api as inbox
from second_brain.interfaces.web import web_language
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Cycles, Planning
from second_brain.projects import api as projects
from second_brain.vault import api as vault


class InboxMixedLineCitationsTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "MixedVault")
        self.batch = inbox.Batch(self.root)
        self.routing = inbox.Routing(self.root)
        self.planning = Planning(self.root)
        self.okr = KeyResults(self.root)

        self.it = storage.read_record(storage.create(self.root, "direction", "ИТ-проекты"))["id"]
        self.personal = storage.read_record(storage.create(self.root, "direction", "Личная жизнь"))["id"]
        self.perfume = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]

        self.it_rule = self.routing.set_rule(
            self.it, "Разбор ИТ-проектов.", ["event", "summary", "status"], ["shared", "personal"],
        )
        self.personal_rule = self.routing.set_rule(
            self.personal, "Личные дела.", ["event", "summary"], ["shared", "personal"],
        )
        self.perfume_rule = self.routing.set_rule(
            self.perfume, "Парфюмерия.", ["event", "summary"], ["shared", "personal"],
        )

        self.proj_a = storage.read_record(storage.create(self.root, "project", "Нагрузка А", direction=self.it))["id"]
        self.proj_b = storage.read_record(storage.create(self.root, "project", "Нагрузка Б", direction=self.it))["id"]
        self.proj_p = storage.read_record(storage.create(self.root, "project", "Ремонт", direction=self.personal))["id"]
        self.proj_s = storage.read_record(storage.create(self.root, "project", "Аромат №1", direction=self.perfume))["id"]

    def _capture(self, name: str, content: str) -> dict[str, object]:
        path = self.root / "Inbox" / f"{name}.md"
        path.write_text(content, encoding="utf-8")
        return next(row for row in self.batch.pending() if row["path"] == f"Inbox/{name}.md")

    def _event(
        self,
        *,
        line: int,
        quote: str,
        project: str | None = None,
        direction: str | None = None,
        rule_revision: str | None = None,
        **extra: object,
    ) -> dict[str, object]:
        direction_id = direction or self.it
        if project is not None:
            rev = projects.read_updates(self.root, project)["revision"]
            base: dict[str, object] = {
                "kind": "project_event",
                "direction": direction_id,
                "project": project,
                "expected_revision": rev,
            }
        else:
            rev = projects.read_updates(self.root, direction_id)["revision"]
            base = {
                "kind": "direction_event",
                "direction": direction_id,
                "expected_revision": rev,
            }
        if rule_revision is None:
            rule_revision = self.routing.rule(self.routing.direction(direction_id))["revision"]
        return {**base, "rule_revision": rule_revision, "line": line, "quote": quote, **extra}

    def test_disjoint_additional_citation_allowed_next_to_open_owner_question_and_technical_triage(self) -> None:
        cases = [
            ("ИТ", self.it, self.proj_a, "Синк 25.12.2026", "По сервису А переносим релиз в Q1.", "По сервису Б спорный бюджет.", "По сервису В битый проект."),
            ("Личное", self.personal, self.proj_p, "План 25.12.2026", "Заказали краску для стен.", "Выбрать цвет двери?", "Битый проект ремонта."),
            ("Парфюм", self.perfume, self.proj_s, "Проба 25.12.2026", "Фиксируем долю бергамота.", "Уточнить поставщика ириса?", "Битый проект аромата."),
        ]
        for label, direction_id, project_id, date_part, ok_part, q_part, bad_part in cases:
            with self.subTest(direction=label):
                line1 = f"{date_part}. {ok_part} {q_part} {bad_part}"
                line2 = f"Сопутствующее решение ({label})."
                item = self._capture(f"mixed-{label}", f"{line1}\n{line2}")
                result = self.batch.apply({
                    "path": item["path"],
                    "revision": item["revision"],
                    "default_context": True,
                    "actions": [
                        {"kind": "triage", "line": 1, "quote": q_part, "reason": "Уточните детали."},
                        self._event(
                            line=1, quote=bad_part, direction=direction_id, project=project_id,
                            targets=[{"kind": "project", "id": "missing-project", "revision": "r1", "text": "Нет"}],
                            fact_key="bad",
                        ),
                        self._event(
                            line=1, quote=ok_part, direction=direction_id, project=project_id,
                            date="2026-12-25", sources=[{"line": 1, "quote": date_part}],
                        ),
                        self._event(
                            line=2, quote=line2, direction=direction_id, project=project_id,
                            date="2026-12-25", sources=[{"line": 1, "quote": date_part}],
                        ),
                    ],
                })
                self.assertEqual(len(result["applied"]), 2, result)
                self.assertEqual([a["date"] for a in result["applied"]], ["2026-12-25", "2026-12-25"])
                triage_by_quote = {row["quote"]: row for row in result["triage"]}
                self.assertEqual(set(triage_by_quote), {q_part, bad_part})
                self.assertEqual(triage_by_quote[q_part]["triageKind"], "owner_question")
                self.assertEqual(triage_by_quote[bad_part]["triageKind"], "technical")
                self.assertEqual(triage_by_quote[bad_part]["reasonCode"], "invalid_target_link")
                self.assertTrue(triage_by_quote[bad_part]["retryable"])

    def test_additional_citation_on_mixed_line_protects_private_and_skipped_excerpts_without_leaks(self) -> None:
        secret = "СЕКРЕТ_ЗАРПЛАТА_777"
        skipped_text = "ШУМ_ПРОПУСК_888"
        line1 = f"Синк 25.12.2026. Личная заметка: {secret}. Пропущенный блок: {skipped_text}."
        line2 = "Общий вывод по нагрузке."
        line3 = "Попытка сослаться на личное."
        line4 = "Попытка подбора несуществующей цитаты."
        line5 = "Попытка сослаться на пропущенное."
        item = self._capture("privacy-mixed", "\n".join([line1, line2, line3, line4, line5]))
        result = self.batch.apply({
            "path": item["path"],
            "revision": item["revision"],
            "default_context": True,
            "actions": [
                {
                    "kind": "person", "direction": self.it, "rule_revision": self.it_rule["revision"],
                    "person": {"new": True, "name": "Ирина"}, "fact_kind": "observation",
                    "visibility": "personal", "line": 1, "quote": f"Личная заметка: {secret}.",
                },
                {
                    "kind": "context", "line": 1, "quote": f"Пропущенный блок: {skipped_text}.", "skip": True,
                },
                self._event(
                    line=2, quote=line2, project=self.proj_a,
                    date="2026-12-25", sources=[{"line": 1, "quote": "Синк 25.12.2026"}],
                ),
                self._event(
                    line=3, quote=line3, project=self.proj_a,
                    sources=[{"line": 1, "quote": secret}],
                ),
                self._event(
                    line=4, quote=line4, project=self.proj_a,
                    sources=[{"line": 1, "quote": "выдуманный текст которого нет"}],
                ),
                self._event(
                    line=5, quote=line5, project=self.proj_a,
                    sources=[{"line": 1, "quote": skipped_text}],
                ),
            ],
        })
        self.assertEqual([a["kind"] for a in result["applied"]], ["person", "project_event"])
        self.assertEqual(result["applied"][1]["line"], 2)
        self.assertEqual(result["applied"][1]["date"], "2026-12-25")

        triage_by_line = {row["line"]: row for row in result["triage"]}
        self.assertEqual(set(triage_by_line), {3, 4, 5})
        for line_no in (3, 4, 5):
            row = triage_by_line[line_no]
            self.assertEqual(row["triageKind"], "technical")
            self.assertEqual(row["reasonCode"], "source_restricted")
            self.assertFalse(row["retryable"])
            self.assertEqual(row["blockedSource"]["role"], "additional")
            self.assertEqual(row["blockedSource"]["sourceIndex"], 1)
            self.assertEqual(row["blockedSource"]["additionalIndex"], 0)
            self.assertEqual(row["blockedSource"]["line"], 1)
        self.assertEqual(triage_by_line[3]["blockedBy"], {"kind": "visibility_restriction"})
        self.assertEqual(triage_by_line[4]["blockedBy"], {"kind": "visibility_restriction"})
        self.assertEqual(triage_by_line[5]["blockedBy"]["kind"], "skipped_context")
        self.assertEqual(triage_by_line[5]["blockedBy"]["stepIndex"], 1)

        dumped_ru = json.dumps(result, ensure_ascii=False)
        self.assertNotIn(secret, dumped_ru)
        self.assertNotIn(skipped_text, dumped_ru)
        en_triage = web_language.english_response("/api/inbox/triage", {"items": self.batch.triage()})
        dumped_en = json.dumps(en_triage, ensure_ascii=False)
        self.assertNotIn(secret, dumped_en)
        self.assertNotIn(skipped_text, dumped_en)
        for en_item in en_triage["items"]:
            self.assertNotRegex(en_item["reason"], r"[А-Яа-яЁё]")

    def test_overlapping_pending_sibling_returns_retryable_source_pending_and_succeeds_after_resolution(self) -> None:
        line1 = "Встреча 28.12.2026. Переносим задачу Альфа в Q1 2027."
        item = self._capture("pending-overlap", line1)
        event_action = self._event(
            line=1, quote="Переносим задачу Альфа в Q1 2027.", project=self.proj_a,
            date="2026-12-28", sources=[{"line": 1, "quote": "Встреча 28.12.2026."}],
        )
        first = self.batch.apply({
            "path": item["path"],
            "revision": item["revision"],
            "actions": [
                {"kind": "triage", "line": 1, "quote": "Встреча 28.12.2026.", "reason": "Подтвердите дату встречи."},
                event_action,
            ],
        })
        self.assertEqual(first["applied"], [])
        owner_q = next(r for r in first["triage"] if r["triageKind"] == "owner_question")
        pending_t = next(r for r in first["triage"] if r["triageKind"] == "technical")
        self.assertEqual(pending_t["reasonCode"], "source_pending")
        self.assertTrue(pending_t["retryable"])
        self.assertEqual(pending_t["blockedSource"]["role"], "additional")
        self.assertEqual(pending_t["blockedSource"]["sourceIndex"], 1)
        self.assertEqual(pending_t["blockedSource"]["additionalIndex"], 0)
        self.assertEqual(pending_t["blockedSource"]["line"], 1)
        self.assertEqual(pending_t["blockedBy"], {
            "kind": "owner_question",
            "triageId": owner_q["id"],
            "job": "initial",
            "stepIndex": 0,
            "actionKind": "triage",
            "line": 1,
        })
        self.assertIn(owner_q["id"], pending_t["reason"])

        en_triage = web_language.english_response("/api/inbox/triage", {"items": [pending_t]})
        self.assertNotRegex(en_triage["items"][0]["reason"], r"[А-Яа-яЁё]")
        self.assertIn(owner_q["id"], en_triage["items"][0]["reason"])

        # Resolve and apply the blocking owner question as shared context.
        resolved = self.batch.resolve(owner_q["id"], "Да, общая встреча 28.12.2026.")
        self.batch.apply({
            "path": item["path"],
            "revision": item["revision"],
            "triage_id": owner_q["id"],
            "clarification_revision": resolved["clarification_revision"],
            "actions": [{"kind": "context", "line": 1, "quote": "Встреча 28.12.2026."}],
        })

        # Retrying the previously blocked action now succeeds and auto-archives the completed Inbox item.
        retried = self.batch.retry(pending_t["id"], [event_action])
        self.assertEqual(retried["triage"], [])
        self.assertEqual(len(retried["applied"]), 1)
        self.assertEqual(retried["applied"][0]["date"], "2026-12-28")
        self.assertEqual(self.batch.triage(), [])
        self.assertEqual(retried["check"]["status"], "ok")
        self.assertFalse((self.root / str(item["path"])).exists())
        self.assertTrue((self.root / "Archive" / str(item["path"])).is_file())
        self.assertEqual(vault.check_vault(self.root)["issues"]["items"], [])

    def test_source_pending_becomes_source_restricted_if_blocker_resolved_as_personal(self) -> None:
        line1 = "Личный разговор 28.12.2026. Итог по нагрузке."
        item = self._capture("pending-to-private", line1)
        event_action = self._event(
            line=1, quote="Итог по нагрузке.", project=self.proj_a,
            date="2026-12-28", sources=[{"line": 1, "quote": "Личный разговор 28.12.2026."}],
        )
        first = self.batch.apply({
            "path": item["path"],
            "revision": item["revision"],
            "actions": [
                {"kind": "triage", "line": 1, "quote": "Личный разговор 28.12.2026.", "reason": "Это личная встреча?"},
                event_action,
            ],
        })
        owner_q = next(r for r in first["triage"] if r["triageKind"] == "owner_question")
        pending_t = next(r for r in first["triage"] if r["triageKind"] == "technical")
        self.assertEqual(pending_t["reasonCode"], "source_pending")

        resolved = self.batch.resolve(owner_q["id"], "Да, оставить личным.")
        self.batch.apply({
            "path": item["path"],
            "revision": item["revision"],
            "triage_id": owner_q["id"],
            "clarification_revision": resolved["clarification_revision"],
            "actions": [{"kind": "context", "line": 1, "quote": "Личный разговор 28.12.2026.", "personal": True}],
        })

        retried = self.batch.retry(pending_t["id"], [event_action])
        self.assertEqual(retried["applied"], [])
        restricted, = retried["triage"]
        self.assertEqual(restricted["reasonCode"], "source_restricted")
        self.assertFalse(restricted["retryable"])
        self.assertEqual(restricted["blockedBy"], {"kind": "visibility_restriction"})
        self.assertNotIn("Личный разговор", json.dumps(retried, ensure_ascii=False))
        with self.assertRaises(storage.ConflictError):
            self.batch.retry(restricted["id"], [event_action])

    def test_interconnected_owner_clarifications_on_same_line_and_clean_archiving(self) -> None:
        line1 = "Цели Q1 28.12.2026. По проекту А согласован перенос. По проекту Б согласован перенос после А."
        item = self._capture("interconnected-clarifications", line1)
        first = self.batch.apply({
            "path": item["path"],
            "revision": item["revision"],
            "actions": [
                {"kind": "context", "line": 1, "quote": "Цели Q1 28.12.2026."},
                {"kind": "triage", "line": 1, "quote": "По проекту А согласован перенос.", "reason": "Подтвердите проект А."},
                {"kind": "triage", "line": 1, "quote": "По проекту Б согласован перенос после А.", "reason": "Подтвердите проект Б."},
            ],
        })
        q_a, q_b = first["triage"]
        ans_a = self.batch.resolve(q_a["id"], "Да, записать в Нагрузка А.")
        ans_b = self.batch.resolve(q_b["id"], "Да, записать в Нагрузка Б со ссылкой на А.")

        # Apply Q_A while Q_B is still ready on the same line (disjoint date source on line 1 must work).
        applied_a = self.batch.apply({
            "path": item["path"],
            "revision": item["revision"],
            "triage_id": q_a["id"],
            "clarification_revision": ans_a["clarification_revision"],
            "actions": [self._event(
                line=1, quote="По проекту А согласован перенос.", project=self.proj_a,
                date="2026-12-28", sources=[{"line": 1, "quote": "Цели Q1 28.12.2026."}],
            )],
        })
        self.assertEqual(applied_a["triage"], [])
        self.assertEqual(len(applied_a["applied"]), 1)

        # Apply Q_B referencing both the date header and Q_A's now-completed fragment on the same line.
        applied_b = self.batch.apply({
            "path": item["path"],
            "revision": item["revision"],
            "triage_id": q_b["id"],
            "clarification_revision": ans_b["clarification_revision"],
            "actions": [self._event(
                line=1, quote="По проекту Б согласован перенос после А.", project=self.proj_b,
                date="2026-12-28",
                sources=[
                    {"line": 1, "quote": "Цели Q1 28.12.2026."},
                    {"line": 1, "quote": "По проекту А согласован перенос."},
                ],
            )],
        })
        self.assertEqual(applied_b["triage"], [])
        self.assertEqual(len(applied_b["applied"]), 1)
        self.assertEqual(self.batch.triage(), [])
        self.assertEqual(applied_b["check"]["status"], "ok")
        self.assertFalse((self.root / str(item["path"])).exists())
        self.assertTrue((self.root / "Archive" / str(item["path"])).is_file())

    def test_technical_sibling_chain_retry_order_and_loop_stop(self) -> None:
        task_a = self.planning.create_task("Тест А", project=self.proj_a, due="2027-03-01")["id"]
        plan_id = self.planning.create_plan("OKR Q1 2027")["id"]
        self.planning.add_task(plan_id, task_a)
        goal_id = self.okr.create_objective("Цель 1", plan_id=plan_id, direction=self.it)["id"]
        kr_linked = self.okr.create("КР связанный", objective_id=goal_id, task_ids=[task_a])["id"]
        kr_unrelated = self.okr.create("КР чужой", objective_id=goal_id)["id"]

        line1 = "Релиз 28.12.2026 по проекту А. Влияние на проект Б."
        item = self._capture("tech-chain", line1)
        bad_action = self._event(
            line=1, quote="Релиз 28.12.2026 по проекту А.", project=self.proj_a,
            date="2026-12-28", fact_key="rel-a",
            targets=[{
                "kind": "key_result", "id": kr_unrelated, "plan_id": plan_id,
                "revision": self.okr.show(kr_unrelated)["revision"], "text": "Влияет на КР",
            }],
        )
        dependent_action = self._event(
            line=1, quote="Влияние на проект Б.", project=self.proj_b,
            date="2026-12-28",
            sources=[{"line": 1, "quote": "Релиз 28.12.2026 по проекту А."}],
        )
        first = self.batch.apply({
            "path": item["path"],
            "revision": item["revision"],
            "actions": [bad_action, dependent_action],
        })
        q0, q1 = first["triage"]
        self.assertEqual(q0["reasonCode"], "invalid_target_link")
        self.assertEqual(q1["reasonCode"], "source_pending")
        self.assertEqual(q1["blockedBy"]["triageId"], q0["id"])
        self.assertEqual(q1["blockedBy"]["kind"], "technical")
        self.assertEqual(q1["blockedBy"]["reasonCode"], "invalid_target_link")

        # Fix Q0 first by correcting the target link (allowed on invalid_target_link).
        fixed_action = {
            **bad_action,
            "targets": [{
                "kind": "key_result", "id": kr_linked, "plan_id": plan_id,
                "revision": self.okr.show(kr_linked)["revision"], "text": "Влияет на КР",
            }],
        }
        r0 = self.batch.retry(q0["id"], [fixed_action])
        self.assertEqual(r0["triage"], [])
        self.assertEqual(len(r0["applied"]), 1)

        # Now Q1 unblocks, succeeds on retry, and archives the source file automatically.
        r1 = self.batch.retry(q1["id"], [dependent_action])
        self.assertEqual(r1["triage"], [])
        self.assertEqual(len(r1["applied"]), 1)
        self.assertEqual(self.batch.triage(), [])
        self.assertEqual(r1["check"]["status"], "ok")
        self.assertFalse((self.root / str(item["path"])).exists())
        self.assertTrue((self.root / "Archive" / str(item["path"])).is_file())

        # Premature unchanged retry of source_pending while blocker is still open trips retryStopped.
        item2 = self._capture("tech-chain-stop", "Событие 29.12.2026. Зависимое.")
        dep2 = self._event(
            line=1, quote="Зависимое.", project=self.proj_b,
            date="2026-12-29", sources=[{"line": 1, "quote": "Событие 29.12.2026."}],
        )
        res2 = self.batch.apply({
            "path": item2["path"],
            "revision": item2["revision"],
            "actions": [
                {"kind": "triage", "line": 1, "quote": "Событие 29.12.2026.", "reason": "Уточнить."},
                dep2,
            ],
        })
        pending2 = next(r for r in res2["triage"] if r["reasonCode"] == "source_pending")
        stopped = self.batch.retry(pending2["id"], [dep2])
        self.assertTrue(stopped["triage"][0].get("retryStopped"))
        self.assertFalse(stopped["triage"][0]["retryable"])

    def test_invalid_target_link_vs_revision_conflict_and_rule_conflict_with_revisions(self) -> None:
        task_a = self.planning.create_task("Работа А", project=self.proj_a, due="2027-03-01")["id"]
        plan_open = self.planning.create_plan("Открытый Q1")["id"]
        self.planning.add_task(plan_open, task_a)
        goal_open = self.okr.create_objective("Цель открытая", plan_id=plan_open, direction=self.it)["id"]
        kr_linked = self.okr.create("КР связанный", objective_id=goal_open, task_ids=[task_a])["id"]
        kr_unlinked = self.okr.create("КР несвязанный", objective_id=goal_open)["id"]

        # Cross-direction KR without contextProjects link
        goal_other = self.okr.create_objective("Цель другая", plan_id=plan_open, direction=self.perfume)["id"]
        kr_other = self.okr.create("КР чужого направления", objective_id=goal_other)["id"]

        # Closed historical plan
        plan_closed = self.planning.create_plan("Закрытый Q4")["id"]
        goal_closed = self.okr.create_objective("Цель закрытая", plan_id=plan_closed, direction=self.it)["id"]
        kr_closed = self.okr.create("КР закрытый", objective_id=goal_closed)["id"]
        close_preview = Cycles(self.root).preview(plan_closed)
        Cycles(self.root).close(plan_closed, close_preview["revision"])

        # Linked cross-direction project whose direction rule disables event writes
        proj_a_path = storage.find_record(self.root, self.proj_a)
        link_body = "## Связанные проекты\n\n- " + storage.markdown_link("Нагрузка А", proj_a_path, self.root / "Projects")
        proj_blocked = storage.read_record(
            storage.create(self.root, "project", "Заблокированный", direction=self.perfume, body=link_body),
        )["id"]
        self.routing.set_rule(
            self.perfume, "Только чтение.", project_fields=[], direction_fields=[],
            expected_revision=self.perfume_rule["revision"],
        )

        # 1. Unlinked KR WITH revision -> invalid_target_link (NOT revision_conflict), and retry fixing targets works.
        item1 = self._capture("bad-kr-link", "2026-12-28. Проверка неверной связи КР.")
        act1 = self._event(
            line=1, quote="2026-12-28. Проверка неверной связи КР.", project=self.proj_a,
            date="2026-12-28", fact_key="k1",
            targets=[{
                "kind": "key_result", "id": kr_unlinked, "plan_id": plan_open,
                "revision": self.okr.show(kr_unlinked)["revision"], "text": "Факт",
            }],
        )
        res1 = self.batch.apply({"path": item1["path"], "revision": item1["revision"], "actions": [act1]})
        q1, = res1["triage"]
        self.assertEqual(q1["reasonCode"], "invalid_target_link")
        self.assertTrue(q1["retryable"])
        fixed1 = {
            **act1,
            "targets": [{
                "kind": "key_result", "id": kr_linked, "plan_id": plan_open,
                "revision": self.okr.show(kr_linked)["revision"], "text": "Факт",
            }],
        }
        ok1 = self.batch.retry(q1["id"], [fixed1])
        self.assertEqual(ok1["triage"], [])
        self.assertEqual(len(ok1["applied"]), 1)

        # 2. Cross-direction KR without contextProjects WITH revision -> invalid_target_link.
        item2 = self._capture("bad-cross-kr", "2026-12-28. Чужой КР без контекста.")
        act2 = self._event(
            line=1, quote="2026-12-28. Чужой КР без контекста.", project=self.proj_a,
            date="2026-12-28", fact_key="k2",
            targets=[{
                "kind": "key_result", "id": kr_other, "plan_id": plan_open,
                "revision": self.okr.show(kr_other)["revision"], "text": "Факт",
            }],
        )
        q2, = self.batch.apply({"path": item2["path"], "revision": item2["revision"], "actions": [act2]})["triage"]
        self.assertEqual(q2["reasonCode"], "invalid_target_link")

        # 3. Closed plan KR WITH revision -> invalid_target_link.
        item3 = self._capture("bad-closed-kr", "2026-12-28. Событие в закрытый план.")
        act3 = self._event(
            line=1, quote="2026-12-28. Событие в закрытый план.", project=self.proj_a,
            date="2026-12-28", fact_key="k3",
            targets=[{
                "kind": "key_result", "id": kr_closed, "plan_id": plan_closed,
                "revision": self.okr.show(kr_closed)["revision"], "text": "Факт",
            }],
        )
        q3, = self.batch.apply({"path": item3["path"], "revision": item3["revision"], "actions": [act3]})["triage"]
        self.assertEqual(q3["reasonCode"], "invalid_target_link")

        # 4. Cross-direction project whose rule disallows events -> rule_conflict (NOT revision_conflict).
        item4 = self._capture("bad-rule-proj", "2026-12-28. Событие в запрещённое направление.")
        act4 = self._event(
            line=1, quote="2026-12-28. Событие в запрещённое направление.", project=self.proj_a,
            date="2026-12-28", fact_key="k4",
            targets=[{
                "kind": "project", "id": proj_blocked,
                "revision": projects.read_updates(self.root, proj_blocked)["revision"],
                "text": "Последствие",
            }],
        )
        q4, = self.batch.apply({"path": item4["path"], "revision": item4["revision"], "actions": [act4]})["triage"]
        self.assertEqual(q4["reasonCode"], "rule_conflict")

        # 5. Valid link with genuinely STALE revision -> revision_conflict (destination changes blocked on retry).
        item5 = self._capture("stale-kr-rev", "2026-12-28. Устаревшая ревизия связанного КР.")
        act5 = self._event(
            line=1, quote="2026-12-28. Устаревшая ревизия связанного КР.", project=self.proj_a,
            date="2026-12-28", fact_key="k5",
            targets=[{
                "kind": "key_result", "id": kr_linked, "plan_id": plan_open,
                "revision": "0" * 64, "text": "Факт",
            }],
        )
        q5, = self.batch.apply({"path": item5["path"], "revision": item5["revision"], "actions": [act5]})["triage"]
        self.assertEqual(q5["reasonCode"], "revision_conflict")
        with self.assertRaises(ValueError):
            self.batch.retry(q5["id"], [{**act5, "targets": [{**act5["targets"][0], "id": kr_unlinked}]}])
        refreshed5 = {
            **act5,
            "targets": [{**act5["targets"][0], "revision": self.okr.show(kr_linked)["revision"]}],
        }
        ok5 = self.batch.retry(q5["id"], [refreshed5])
        self.assertEqual(ok5["triage"], [])
        self.assertEqual(len(ok5["applied"]), 1)

    def test_unreviewed_window_returns_source_pending_and_retries_after_window_applied(self) -> None:
        relative = "Inbox/Окна-повтор.md"
        lines = ["Согласовали перенос нагрузки."] + [f"Контекст {n}" for n in range(2, 12)] + ["Синк 25.12.2026"]
        (self.root / relative).write_text("\n".join(lines), encoding="utf-8")

        win1 = inbox.prepare_chunk(self.root, path=relative, window_size=10, overlap=0)
        res1 = inbox.apply_chunk(
            self.root, chunk_id=win1["chunkId"], default_context=True,
            actions=[{
                "kind": "direction_event", "target": self.it, "line": 1,
                "quote": "Согласовали перенос нагрузки.", "date": "2026-12-25",
                "sources": [{"line": 12, "quote": "Синк 25.12.2026"}],
            }],
        )
        self.assertEqual((res1["appliedCount"], res1["triageCount"]), (0, 1))
        pending, = res1["triage"]
        self.assertEqual(pending["reasonCode"], "source_pending")
        self.assertTrue(pending["retryable"])
        self.assertEqual(pending["blockedSource"]["role"], "additional")
        self.assertEqual(pending["blockedSource"]["line"], 12)
        self.assertEqual(pending["blockedBy"], {"kind": "unreviewed_window", "line": 12})

        win2 = inbox.prepare_chunk(self.root, path=relative, window_size=10, overlap=0)
        inbox.apply_chunk(self.root, chunk_id=win2["chunkId"], actions=[], default_context=True)

        retried = self.batch.retry(pending["id"], [self._event(
            line=1, quote="Согласовали перенос нагрузки.", direction=self.it,
            date="2026-12-25", sources=[{"line": 12, "quote": "Синк 25.12.2026"}],
        )])
        self.assertEqual(retried["triage"], [])
        self.assertEqual(len(retried["applied"]), 1)
        self.assertEqual(retried["applied"][0]["date"], "2026-12-25")
        self.assertEqual(retried["check"]["status"], "ok")
        self.assertFalse((self.root / relative).exists())
        self.assertTrue((self.root / "Archive" / relative).is_file())

    def test_recover_triage_accepts_id_and_triage_id_alias_and_rejects_mismatch(self) -> None:
        item1 = self._capture("rec-id", "Личная строка 1.")
        q1, = self.batch.apply({
            "path": item1["path"], "revision": item1["revision"],
            "actions": [self._event(line=1, quote="Личная строка 1.", project=self.proj_a, personal=True)],
        })["triage"]
        self.assertEqual(q1["reasonCode"], "source_restricted")

        # Canonical "id" works.
        p1 = vault.history_operation(self.root, {
            "action": "history_preview",
            "actions": [{"kind": "triage", "source_id": item1["revision"], "id": q1["id"], "close": True, "reason": "Закрытие по id."}],
        })
        self.assertTrue(p1["applicable"], p1)
        vault.history_operation(self.root, {
            "action": "history_apply", "request_id": "rec-triage-id", "revision": p1["revision"],
            "actions": [{"kind": "triage", "source_id": item1["revision"], "id": q1["id"], "close": True, "reason": "Закрытие по id."}],
        })
        self.assertEqual(self.batch.triage(), [])

        # Backwards-compatible "triage_id" alias works too; mismatching id + triage_id is rejected.
        item2 = self._capture("rec-alias", "Личная строка 2.")
        q2, = self.batch.apply({
            "path": item2["path"], "revision": item2["revision"],
            "actions": [self._event(line=1, quote="Личная строка 2.", project=self.proj_a, personal=True)],
        })["triage"]
        bad = vault.history_operation(self.root, {
            "action": "history_preview",
            "actions": [{
                "kind": "triage", "source_id": item2["revision"],
                "id": q2["id"], "triage_id": q1["id"], "close": True, "reason": "Конфликт ключей.",
            }],
        })
        self.assertFalse(bad["applicable"])
        p2 = vault.history_operation(self.root, {
            "action": "history_preview",
            "actions": [{"kind": "triage", "source_id": item2["revision"], "triage_id": q2["id"], "close": True, "reason": "Закрытие по triage_id."}],
        })
        self.assertTrue(p2["applicable"], p2)
        vault.history_operation(self.root, {
            "action": "history_apply", "request_id": "rec-triage-alias", "revision": p2["revision"],
            "actions": [{"kind": "triage", "source_id": item2["revision"], "triage_id": q2["id"], "close": True, "reason": "Закрытие по triage_id."}],
        })
        self.assertEqual(self.batch.triage(), [])


if __name__ == "__main__":
    unittest.main()
