"""Acceptance suite for removing semantic phrasing gates (Scenarios 1-9 & 3 directions)."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import api as core
from second_brain.inbox.api import Batch, Capture, Inbox, Routing, archive_inbox
from second_brain.interfaces.mcp.mcp_server import SecondBrainMCPServer
from second_brain.interfaces.web.intake_web import intake_or_people_route
from second_brain.interfaces.web.okr_web import write as okr_web_write
from second_brain.interfaces.web.web_language import english_response
from second_brain.interfaces.web.workspace_web import get_workspace_route, post_workspace_route
from second_brain.okr.api import KeyResults, Progress, read_readings
from second_brain.people.api import People, parse_facts
from second_brain.planning.api import Deadlines, Gantt, Planning, Schedule, set_outcome
from second_brain.projects.api import ProjectActivity, direction_overview, load_stream_card, parse_layout
from second_brain.vault.api import Workspace, check_vault, history_operation, refresh_all

if __package__:
    from .cli_test_helpers import run_cli_json
    from .helpers.legacy_vault import build_legacy_vault
else:
    from cli_test_helpers import run_cli_json
    from helpers.legacy_vault import build_legacy_vault


def _write_card(path: Path, fields: dict[str, object], body: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = core.patch_header(b"---\n---\n", {"field_lines": {}, "body_start": 3, "md_revision": ""}, fields)
    path.write_bytes(header + body.encode("utf-8"))
    rec, _ = core.parse_record(path, path.read_bytes(), kinds=(str(fields["type"]),), optional_scalars=("due", "forecast", "completed", "status", "unit", "target", "objective_id", "plan_id", "direction", "project", "start"))
    return str(rec["revision"])


def _seed_three_directions(root: Path) -> dict[str, str]:
    run_cli_json(root, "init")
    ids: dict[str, str] = {}
    for key, did, title in (
        ("it", "dir-it", "Управление ИТ-проектами"),
        ("personal", "dir-personal", "Личное"),
        ("perfume", "dir-perfume", "Парфюмерия"),
    ):
        ids[key] = did
        _write_card(root / "Directions" / f"{title}.md", {"type": "direction", "schema_version": 1, "id": did, "title": title}, f"# {title}\n")
        Routing(root).save_rule({
            "direction": did,
            "instructions": f"Правило для {title}",
            "project_fields": ["status", "due", "next_step", "event", "summary"],
            "direction_fields": ["event", "summary", "desk", "next_step"],
            "person_visibilities": ["shared", "personal"],
        })
    for key, pid, did, title in (
        ("proj_it", "proj-it", "dir-it", "Миграция Postgres"),
        ("proj_personal", "proj-personal", "dir-personal", "Марафон"),
        ("proj_perfume", "proj-perfume", "dir-perfume", "Формула амбры"),
    ):
        ids[key] = pid
        _write_card(
            root / "Projects" / f"{title}.md",
            {"type": "project", "schema_version": 1, "id": pid, "title": title, "direction": did},
            f"# {title}\n",
        )
    planning = Planning(root)
    for key, tid, did, pid, title in (
        ("task_it", "task-it", "dir-it", "proj-it", "Подготовить отчёт по Postgres"),
        ("task_personal", "task-personal", "dir-personal", "proj-personal", "План тренировок"),
        ("task_perfume", "task-perfume", "dir-perfume", "proj-perfume", "Закупить масла"),
    ):
        ids[key] = tid
        _write_card(
            root / "Tasks" / f"{title}.md",
            {"type": "task", "schema_version": 1, "id": tid, "title": title, "direction": did, "project": pid},
            f"# {title}\n",
        )
    plan = planning.create_plan("План Q4 2026", period="2026-Q4", request_id="plan-q4")
    ids["plan"] = plan["id"]
    for tid in ("task-it", "task-personal", "task-perfume"):
        planning.add_task(plan["id"], tid)
    obj = KeyResults(root).create_objective("Цели квартала", plan_id=plan["id"], direction="dir-it", request_id="obj-it")
    ids["obj"] = obj["id"]
    kr = KeyResults(root).create("Выпуск релизов", unit="%", objective_id=obj["id"], target=100, task_ids=["task-it"], request_id="kr-it")
    ids["kr"] = kr["id"]
    return ids


def _rule_rev(root: Path, did: str) -> str:
    return str(next(r for r in Routing(root).rules() if r["direction"] == did)["revision"])


def _ingest_note(root: Path, title: str, text: str, actions: list[dict[str, object]]) -> dict[str, object]:
    item = Capture(root).save_text(text, title)
    batch = Batch(root)
    pending = next(row for row in batch.pending() if row["path"] == item["path"])
    return batch.apply({"path": item["path"], "revision": pending["revision"], "actions": actions})


def _proj_rev(root: Path, identifier: str) -> str:
    return str(load_stream_card(root, identifier)[2]["revision"])


def _ingest_task_work(root: Path, title: str, text: str, did: str, pid: str, tid: str, day: str) -> tuple[dict[str, object], dict[str, object]]:
    proj_rev = _proj_rev(root, pid)
    task_rev = Planning(root).task(tid)["revision"]
    res = _ingest_note(root, title, text, [{
        "line": 1, "quote": text, "kind": "project_event", "direction": did, "project": pid,
        "rule_revision": _rule_rev(root, did), "expected_revision": proj_rev, "date": day,
        "summary": text, "targets": [{"kind": "task", "id": tid, "revision": task_rev, "summary": text}],
    }])
    detail = Gantt(root).detail(tid, all_entries=True)
    return res, detail["latest"][0]


class RemoveSemanticChecksAcceptanceTests(unittest.TestCase):
    def test_scenario_1_quoted_work_without_phrasing_gates(self) -> None:
        phrases = [
            ("По отчёту. Отправил коллегам 2026-10-01", "dir-it", "proj-it", "task-it", 50, "2026-10-01"),
            ("По Postgres. Отчёт я коллегам скинул. 2026-10-02", "dir-it", "proj-it", "task-it", 50, "2026-10-02"),
            ("Отправил коллегам без вводной 2026-10-03", "dir-it", "proj-it", "task-it", 50, "2026-10-03"),
            ("Sent report to colleagues 2026-10-04", "dir-personal", "proj-personal", "task-personal", 50, "2026-10-04"),
            ("Отчёт у коллег (без глагола) 2026-10-05", "dir-perfume", "proj-perfume", "task-perfume", 50, "2026-10-05"),
            ("К работе пока не приступали 2026-10-06", "dir-it", "proj-it", "task-it", 50, "2026-10-06"),
        ]
        for idx, (text, did, pid, tid, pct, day) in enumerate(phrases):
            with self.subTest(idx=idx, text=text):
                with TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    _seed_three_directions(root)
                    res, ev = _ingest_task_work(root, f"Заметка {idx}", text, did, pid, tid, day)
                    self.assertEqual(res["triage"], [])
                    self.assertEqual(res.get("warnings", []), [])
                    Progress(root).set_readiness(
                        tid, value=pct, date=day, kind="estimate", revision=Planning(root).task(tid)["revision"],
                        actor="ai", reason=f"Оценка: {text}", source=ev["sources"][0], work_event_id=ev["id"],
                    )
                    rows = Progress(root).readiness(tid)
                    self.assertEqual(rows["total"], 1)
                    self.assertEqual(rows["readiness"]["value"], str(pct))

    def test_scenario_2_adjacent_ratio_and_zero_rule_across_cli_mcp_web(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ids = _seed_three_directions(root)
            res, ev = _ingest_task_work(root, "Смежное число", "У других 2 из 3 сделано в 2026-10-10", "dir-it", "proj-it", "task-it", "2026-10-10")
            self.assertEqual(res["triage"], [])
            Progress(root).set_readiness(
                "task-it", value=100, date="2026-10-10", kind="estimate",
                revision=Planning(root).task("task-it")["revision"], actor="ai",
                reason="Закрыто по смежному отчёту", source=ev["sources"][0], work_event_id=ev["id"],
            )
            task = Planning(root).task("task-it")
            self.assertEqual(Progress(root).readiness("task-it")["readiness"]["value"], "100")
            self.assertIsNone(task.get("completed"))
            self.assertIsNone(KeyResults(root).show(ids["kr"])["measurement"])

            # Empty field vs explicit 0% vs 0% without data (allow_zero_without_data=False vs True)
            self.assertIsNone(Progress(root).readiness("task-personal")["readiness"])
            # Toggle via CLI -> MCP -> Web; test 0% without data on project card line before & after allow_zero_without_data=True
            p_path = root / "Projects" / "Марафон.md"
            p_rec = core.read_record(p_path)
            p_hdr = core.patch_header(p_path.read_bytes(), p_rec, {})
            p_path.write_bytes(p_hdr + "# Марафон\n2026-10-11 Созвон перенесён без цифр\n".encode("utf-8"))
            p_line = p_path.read_text(encoding="utf-8").splitlines().index("2026-10-11 Созвон перенесён без цифр") + 1
            proj_src = {"path": "Projects/Марафон.md", "line": p_line, "quote": "2026-10-11 Созвон перенесён без цифр"}
            with self.assertRaises(core.ConflictError):
                Progress(root).set_readiness(
                    "task-personal", value=0, date="2026-10-11", kind="estimate",
                    revision=Planning(root).task("task-personal")["revision"], actor="ai",
                    reason="Без данных", source=proj_src,
                )

            rule = next(r for r in Routing(root).rules() if r["direction"] == "dir-personal")
            with self.assertRaises(core.ConflictError):
                Routing(root).save_rule({
                    "direction": "dir-personal", "instructions": rule["instructions"],
                    "expected_revision": "0" * 64, "allow_zero_without_data": True,
                })
            cli_out = run_cli_json(
                root, "inbox-rule", "--allow-zero-without-data",
                stdin=json.dumps({"direction": "dir-personal", "instructions": rule["instructions"], "expected_revision": rule["revision"]}),
            )
            self.assertTrue(cli_out["allow_zero_without_data"])
            mcp = SecondBrainMCPServer(root)
            mcp_out = mcp.call_tool("inbox_manage", {
                "action": "save_rule", "direction": "dir-personal", "instructions": rule["instructions"],
                "revision": cli_out["revision"], "allow_zero_without_data": False,
            })["structuredContent"]
            self.assertFalse(mcp_out["allow_zero_without_data"])
            _, web_out = post_workspace_route(
                Workspace(root), None, People(root), "/api/inbox/rule",
                {"direction": "dir-personal", "instructions": rule["instructions"], "expected_revision": mcp_out["revision"], "allow_zero_without_data": True},
                language="ru",
            )
            self.assertTrue(web_out["allow_zero_without_data"])
            t_rev = Planning(root).task("task-personal")["revision"]
            Progress(root).set_readiness(
                "task-personal", value=0, date="2026-10-11", kind="estimate",
                revision=t_rev, actor="ai", reason="Пока 0%", source=proj_src,
            )
            self.assertEqual(Progress(root).readiness("task-personal")["readiness"]["value"], "0")
            self.assertNotEqual(Planning(root).task("task-personal")["revision"], t_rev)

    def test_scenario_3_corroboration_guards_and_independent_events(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            _seed_three_directions(root)
            cap1 = Capture(root).save_text("Этап 1 готов 2026-10-10\nВторой пункт строки: старт 2026-10-11", "Отчёт 1")
            cap2 = Capture(root).save_text("Подтверждение этапа 1 2026-10-10", "Отчёт 2")
            p1 = next(r for r in Batch(root).pending() if r["path"] == cap1["path"])
            p2 = next(r for r in Batch(root).pending() if r["path"] == cap2["path"])
            b1 = Batch(root).apply({
                "path": cap1["path"], "revision": p1["revision"],
                "actions": [
                    {"line": 1, "quote": "Этап 1 готов 2026-10-10", "kind": "project_event", "direction": "dir-it",
                     "project": "proj-it", "rule_revision": _rule_rev(root, "dir-it"),
                     "expected_revision": _proj_rev(root, "proj-it"),
                     "date": "2026-10-10", "summary": "Этап 1 готов",
                     "targets": [{"kind": "task", "id": "task-it", "revision": Planning(root).task("task-it")["revision"], "summary": "Этап 1 готов"}]},
                    {"line": 2, "quote": "Второй пункт строки: старт 2026-10-11", "kind": "context"},
                ],
            })
            detail = Gantt(root).detail("task-it", all_entries=True)
            ev = detail["latest"][0]
            ev_id = ev["id"]
            orig1 = {k: ev["sources"][0][k] for k in ("id", "path", "line", "ref", "quote")}

            b2 = Batch(root).apply({
                "path": cap2["path"], "revision": p2["revision"],
                "actions": [{
                    "line": 1, "quote": "Подтверждение этапа 1 2026-10-10", "kind": "context",
                    "direction": "dir-it", "rule_revision": _rule_rev(root, "dir-it"),
                    "expected_revision": _proj_rev(root, "proj-it"),
                    "date": "2026-10-10",
                    "targets": [{"kind": "task", "id": "task-it", "revision": Planning(root).task("task-it")["revision"]}],
                    "same_as": {"source_id": b1["source"]["id"], "event_id": b1["applied"][0]["eventId"]},
                }],
            })
            self.assertEqual(b2["triage"], [])
            ev_after = next(item for item in Gantt(root).detail("task-it", all_entries=True)["latest"] if item["id"] == ev_id)
            self.assertEqual(len(ev_after["sources"]), 2)
            orig2 = {k: ev_after["sources"][1][k] for k in ("id", "path", "line", "ref", "quote")}

            rev = Planning(root).task("task-it")["revision"]
            r1 = Progress(root).set_readiness(
                "task-it", value=70, date="2026-10-10", kind="estimate", revision=rev, actor="ai",
                reason="Оценка по 2 источникам", sources=[orig2, orig1], work_event_id=ev_id,
            )
            self.assertEqual(r1["readiness"]["value"], "70")
            r2 = Progress(root).set_readiness(
                "task-it", value=70, date="2026-10-10", kind="estimate", revision=r1["revision"], actor="ai",
                reason="Оценка по 2 источникам", sources=[orig1, orig2], work_event_id=ev_id,
            )
            self.assertEqual(len(read_readings(Planning(root).find("task", "task-it")[2], root=root)), 1)

            for kwargs in (
                {"value": 75, "sources": [orig1, orig2], "work_event_id": "foreign-event", "exc": core.ConflictError},
                {"value": 75, "sources": [{**orig1, "quote": "Подделка"}], "work_event_id": ev_id, "exc": ValueError},
                {"value": 75, "sources": [orig1, orig1], "work_event_id": ev_id, "exc": core.ConflictError},
                {"value": 75, "sources": [orig1, orig2], "work_event_id": ev_id, "exc": core.ConflictError},
            ):
                exc = kwargs.pop("exc")
                with self.assertRaises(exc):
                    Progress(root).set_readiness(
                        "task-it", date="2026-10-10", kind="estimate", revision=r2["revision"], actor="ai",
                        reason="Повтор", **kwargs,
                    )

            cap3 = Capture(root).save_text("Факт 80% по этапу 2026-10-13 и еще 85% в той же строке 2026-10-13", "Факт 80")
            p3 = next(r for r in Batch(root).pending() if r["path"] == cap3["path"])
            b3 = Batch(root).apply({
                "path": cap3["path"], "revision": p3["revision"],
                "actions": [
                    {"line": 1, "quote": "Факт 80% по этапу 2026-10-13", "kind": "project_event", "direction": "dir-it",
                     "project": "proj-it", "rule_revision": _rule_rev(root, "dir-it"),
                     "expected_revision": _proj_rev(root, "proj-it"),
                     "date": "2026-10-13", "summary": "Событие А", "fact_key": "part-a",
                     "targets": [{"kind": "task", "id": "task-it", "revision": Planning(root).task("task-it")["revision"], "summary": "Событие А"}]},
                    {"line": 1, "quote": "еще 85% в той же строке 2026-10-13", "kind": "project_event", "direction": "dir-it",
                     "project": "proj-it", "rule_revision": _rule_rev(root, "dir-it"),
                     "expected_revision": _proj_rev(root, "proj-it"),
                     "date": "2026-10-13", "summary": "Событие Б", "fact_key": "part-b",
                     "targets": [{"kind": "task", "id": "task-it", "revision": Planning(root).task("task-it")["revision"], "summary": "Событие Б"}]},
                ],
            })
            self.assertEqual(b3["triage"], [])
            latest_ids = [i["id"] for i in Gantt(root).detail("task-it", all_entries=True)["latest"] if i["id"] != ev_id]
            self.assertEqual(len(latest_ids), 2)
            ev_a, ev_b = latest_ids[0], latest_ids[1]
            ev_a_src = next(i for i in Gantt(root).detail("task-it", all_entries=True)["latest"] if i["id"] == ev_a)["sources"][0]
            manual_res = Progress(root).set_readiness(
                "task-it", value=80, date="2026-10-13", kind="fact", revision=Planning(root).task("task-it")["revision"],
                actor="manual", owner_confirmed=True, reason="Владелец подтвердил", sources=[ev_a_src], work_event_id=ev_a,
            )
            self.assertEqual(manual_res["readiness"]["value"], "80")
            ev_b_src = next(i for i in Gantt(root).detail("task-it", all_entries=True)["latest"] if i["id"] == ev_b)["sources"][0]
            with self.assertRaises(core.ConflictError):
                Progress(root).set_readiness(
                    "task-it", value=85, date="2026-10-13", kind="estimate", revision=manual_res["revision"],
                    actor="ai", reason="Обход ручного", sources=[ev_b_src], work_event_id=ev_b,
                )

    def test_scenario_4_metrics_and_schedule_across_roles_and_literal_span(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ids = _seed_three_directions(root)
            note_body = (
                "# Метрики и прогноз\n"
                "Факт: 80% по итогам 2026-10-14\n"
                "План: 80% на 2026-10-14\n"
                "Прогноз: 80% на 2026-10-14\n"
                "Prévision: 80% le 2026-10-14\n"
                "Не 80%, ждём релиз 2026-10-14\n"
                "Порог пройден: 2026-10-14\n"
                "Стало 80% и 90% к 2026-10-14\n"
                "Прогноз сдачи: 2026-11-20\n"
            )
            _write_card(root / "Notes" / "Метрики.md", {"type": "note", "schema_version": 1, "id": "note-m", "title": "Метрики", "direction": "dir-it"}, note_body)
            note_rec = core.read_record(root / "Notes" / "Метрики.md", include_raw=True)
            base_line = int(note_rec["body_start"])
            lines = note_body.splitlines()
            kr_svc = KeyResults(root)
            kr_rev = kr_svc.show(ids["kr"])["revision"]
            for idx in range(1, 6):
                q = lines[idx]
                kr_rev = kr_svc.measure(ids["kr"], value=80, date="2026-10-14", source={"path": "Notes/Метрики.md", "line": base_line + idx, "quote": q}, revision=kr_rev)["revision"]
            with self.assertRaises(ValueError):
                kr_svc.measure(ids["kr"], value=81, date="2026-10-14", source={"path": "Notes/Метрики.md", "line": base_line + 1, "quote": lines[1]}, revision=kr_rev)
            q_both = lines[7]
            span_90 = [q_both.index("90%"), q_both.index("90%") + len("90%")]
            m_90 = kr_svc.measure(ids["kr"], value=90, date="2026-10-14", source={"path": "Notes/Метрики.md", "line": base_line + 7, "quote": q_both}, literal_span=span_90, revision=kr_rev)
            self.assertEqual(m_90["measurement"]["value"], "90")
            c_res = kr_svc.add_criterion(ids["kr"], title="Допуск", kind="boolean", revision=m_90["revision"], request_id="crit-bool")
            c_id = c_res["criteria"][0]["id"]
            b_true = kr_svc.observe_criterion(ids["kr"], c_id, value=True, date="2026-10-14", source={"path": "Notes/Метрики.md", "line": base_line + 6, "quote": lines[6]}, revision=c_res["revision"])
            self.assertIs(b_true["criteria"][0]["measurement"]["value"], True)
            with self.assertRaises(ValueError):
                kr_svc.observe_criterion(ids["kr"], c_id, value=80, date="2026-10-14", source={"path": "Notes/Метрики.md", "line": base_line + 1, "quote": lines[1]}, revision=b_true["revision"])
            sched = Schedule(root)
            prev = sched.preview("task-it", "forecast", "2026-11-20", actor="ai", reason="Прогноз по заметке", sources=[{"id": "note-m", "path": "Notes/Метрики.md", "line": base_line + 8, "quote": lines[8]}])
            applied = sched.apply("task-it", "forecast", "2026-11-20", prev["revision"], actor="ai", reason="Прогноз по заметке", sources=[{"id": "note-m", "path": "Notes/Метрики.md", "line": base_line + 8, "quote": lines[8]}])
            self.assertEqual(applied["forecast"], "2026-11-20")

    def test_scenario_5_dates_clearing_rescheduling_and_authority_guards(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            ids = _seed_three_directions(root)
            line = "Q1 2027 не подходит; перенос 01.03.2027, отчёт 05.03.2027, not 20.04.2027 — заказчик согласовал"
            b = _ingest_note(root, "Перенос", line, [{
                "line": 1, "quote": line, "kind": "project_event", "direction": "dir-it",
                "project": "proj-it", "rule_revision": _rule_rev(root, "dir-it"),
                "expected_revision": _proj_rev(root, "proj-it"),
                "summary": "Согласована новая дата",
                "date": "2027-03-01", "date_basis": {"expression": "01.03.2027", "source": 0},
                "reported_on": "2027-03-05", "reported_basis": {"expression": "05.03.2027", "source": 0},
            }])
            self.assertEqual(b["triage"], [])
            # Schedule forecast using explicit date_basis on "not 20.04.2027"
            ev_row = next(e for e, _, _ in parse_layout(load_stream_card(root, "proj-it")[2], root=root)[1] if e["field"] == "event")
            src_ref = {k: ev_row["sources"][0][k] for k in ("id", "path", "line", "ref", "quote")}
            sched = Schedule(root)
            prev = sched.preview("task-it", "forecast", "2027-04-20", actor="ai", reason="Сдвиг прогноза", sources=[src_ref], date_basis={"expression": "20.04.2027", "source": 0})
            app = sched.apply("task-it", "forecast", "2027-04-20", prev["revision"], actor="ai", reason="Сдвиг прогноза", sources=[src_ref], date_basis={"expression": "20.04.2027", "source": 0})
            self.assertEqual(app["forecast"], "2027-04-20")
            # Clear completion via set_outcome(completed=None)
            plan_rev = Planning(root).find("plan", ids["plan"])[2]["revision"]
            o1 = set_outcome(root, ids["plan"], f"result/{ids['kr']}", revision=plan_rev, mode="deadline", completed="2026-12-01", reason="Закрыто")
            o2 = set_outcome(root, ids["plan"], f"result/{ids['kr']}", revision=o1["revision"], mode="deadline", completed=None, reason="Снятие")
            self.assertIsNone(o2["outcome"]["completed"])
            dl = Deadlines(root)
            with self.assertRaises(ValueError):
                dl.preview("task-it", "2027-03-01", reason="Перенос срока", customer_decision=False, sources=[src_ref])
            d_prev = dl.preview("task-it", "2027-03-01", reason="Согласовано заказчиком", customer_decision=True, sources=[src_ref], date_basis={"expression": "01.03.2027", "source": 0})
            d_app = dl.apply("task-it", "2027-03-01", d_prev["revision"], reason="Согласовано заказчиком", customer_decision=True, sources=[src_ref], date_basis={"expression": "01.03.2027", "source": 0})
            self.assertEqual(d_app["due"], "2027-03-01")
            o3 = set_outcome(
                root, ids["plan"], f"result/{ids['kr']}", revision=o2["revision"], mode="deadline",
                due_quarter="2027-Q1", reason="Перенос на 2027-Q1", customer_decision=True, sources=[src_ref],
            )
            self.assertEqual(o3["outcome"]["dueQuarter"], "2027-Q1")

    def test_scenario_7_mixed_batch_en_localization_and_loop_stop(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            _seed_three_directions(root)
            secret = "СЕКРЕТНАЯ_СТРОКА_ЛИЧНАЯ"
            text = (
                "Успешное событие проекта 2026-10-15\n"
                "Несуществующий таргет 2026-10-15\n"
                "Неверная цель 2026-10-15\n"
                f"Личная строка: {secret} 2026-10-15\n"
                "Непонятный фрагмент для вопроса\n"
            )
            cap = Capture(root).save_text(text, "Смешанный")
            p = next(r for r in Batch(root).pending() if r["path"] == cap["path"])
            proj_rev = _proj_rev(root, "proj-it")
            r_it = _rule_rev(root, "dir-it")
            applied = Batch(root).apply({
                "path": cap["path"], "revision": p["revision"],
                "actions": [
                    {"line": 1, "quote": "Успешное событие проекта 2026-10-15", "kind": "project_event", "direction": "dir-it",
                     "project": "proj-it", "rule_revision": r_it, "expected_revision": proj_rev,
                     "summary": "Событие принято", "date": "2026-10-15"},
                    {"line": 2, "quote": "Несуществующий таргет 2026-10-15", "kind": "project_event", "direction": "dir-it",
                     "project": "no-such-project", "rule_revision": r_it, "expected_revision": proj_rev,
                     "summary": "Битый таргет", "date": "2026-10-15"},
                    {"line": 3, "quote": "Неверная цель 2026-10-15", "kind": "project_event", "direction": "dir-it",
                     "project": "task-it", "rule_revision": r_it, "expected_revision": proj_rev,
                     "summary": "Неправильный вид цели", "date": "2026-10-15"},
                    {"line": 4, "quote": f"Личная строка: {secret} 2026-10-15", "kind": "project_event", "direction": "dir-it",
                     "project": "proj-it", "rule_revision": r_it, "expected_revision": proj_rev,
                     "summary": "Утечка", "date": "2026-10-15", "personal": True},
                    {"line": 5, "quote": "Непонятный фрагмент для вопроса", "kind": "triage",
                     "reason": "Куда отнести строку 5?"},
                ],
            })
            triage = Batch(root).triage()
            owner_qs = [t for t in triage if t["triageKind"] == "owner_question"]
            tech_ts = [t for t in triage if t["triageKind"] == "technical"]
            self.assertEqual(len(owner_qs), 1)
            restricted = next(t for t in tech_ts if t.get("reasonCode") == "source_restricted")
            self.assertFalse(restricted["retryable"])
            self.assertNotIn(secret, json.dumps(triage, ensure_ascii=False))
            # EN localization via Web + MCP
            _, _, _, _ = (None, None, None, None)
            _, ru_inbox, _, _ = intake_or_people_route(root, People(root), "/api/inbox", {}, request_path="/api/inbox", language="ru")
            self.assertEqual(ru_inbox["triageOpen"], 1)
            self.assertGreaterEqual(ru_inbox["technicalOpen"], 3)
            _, ru_triage, _, _ = intake_or_people_route(root, People(root), "/api/inbox/triage", {}, request_path="/api/inbox/triage", language="ru")
            en_triage = english_response("/api/inbox/triage", ru_triage)
            self.assertNotIn(secret, json.dumps(en_triage, ensure_ascii=False))
            self.assertEqual(len(SecondBrainMCPServer(root, lang="en").call_tool("inbox_read", {"action": "triage"})["structuredContent"]["items"]), len(triage))
            # Unchanged retry loop stop (rootTriageId + retryStopped=True) without re-executing line 1
            bad_link = next(t for t in tech_ts if t.get("reasonCode") == "invalid_target_link")
            same_action = {"line": 2, "quote": "Несуществующий таргет 2026-10-15", "kind": "project_event", "direction": "dir-it",
                           "project": "no-such-project", "rule_revision": r_it, "expected_revision": proj_rev,
                           "summary": "Битый таргет", "date": "2026-10-15"}
            r1 = Batch(root).retry(bad_link["id"], [same_action])
            self.assertEqual(r1["triage"][0]["rootTriageId"], bad_link["id"])
            self.assertTrue(r1["triage"][0].get("retryStopped"))
            with self.assertRaises(core.ConflictError):
                Batch(root).retry(r1["triage"][0]["id"], [same_action])
            # Archive blocked while triage/questions remain open
            arc = archive_inbox(root, apply=True)
            self.assertEqual(arc["archived"], 0)
            self.assertEqual(len([e for e, _, _ in parse_layout(core.read_record(root / "Projects" / "Миграция Postgres.md"), root=root)[1] if e["field"] == "event"]), 1)

    def test_three_directions_coexist_cleanly(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            _seed_three_directions(root)
            for did, pid, q in (
                ("dir-it", "proj-it", "Релиз PostgreSQL 2026-10-20"),
                ("dir-personal", "proj-personal", "Пробежка 10 км 2026-10-20"),
                ("dir-perfume", "proj-perfume", "Мацерация бергамота 2026-10-20"),
            ):
                _ingest_note(root, f"Запись {did}", q, [{
                    "line": 1, "quote": q, "kind": "project_event", "direction": did, "project": pid,
                    "rule_revision": _rule_rev(root, did), "expected_revision": _proj_rev(root, pid),
                    "summary": q, "date": "2026-10-20",
                }])
            ov = direction_overview(root, limit=10)
            by_id = {d["id"]: d for d in ov["items"]}
            self.assertEqual(set(by_id), {"dir-it", "dir-personal", "dir-perfume"})
            self.assertIn("PostgreSQL", by_id["dir-it"]["latest"]["text"])
            self.assertIn("10 км", by_id["dir-personal"]["latest"]["text"])
            self.assertIn("бергамота", by_id["dir-perfume"]["latest"]["text"])

    def test_mcp_plan_gantt_create_preserves_period(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_cli_json(root, "init")
            created = SecondBrainMCPServer(root).call_tool(
                "plan_gantt",
                {"action": "create", "title": "План Q1 2027", "period": "2027-Q1", "request_id": "mcp-q1-2027"},
            )["structuredContent"]
            self.assertEqual(created["period"], "2027-Q1")
            listed = SecondBrainMCPServer(root).call_tool("plan_gantt", {"action": "list"})["structuredContent"]
            self.assertEqual(listed["items"][0]["period"], "2027-Q1")


if __name__ == "__main__":
    unittest.main()
