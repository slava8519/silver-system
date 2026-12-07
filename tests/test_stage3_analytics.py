from http.client import HTTPConnection
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain import mcp_server
from second_brain.interfaces.web import webserver
from second_brain.core import storage
from second_brain.vault import api as history_archive
from second_brain.vault import api as lifecycle
from second_brain.vault import api as vault_check
from second_brain.__main__ import command_line, run as run_cli
from second_brain.okr import okr, okr_links, okr_progress
from second_brain.planning import api as cycles
from second_brain.planning import api as plan_readiness
from second_brain.planning import api as planning
from second_brain.projects import api as direction_analytics
from second_brain.projects import api as project_updates
from second_brain.people.api import People
from second_brain.reports import weekly_evidence, weekly_report


class Stage3AnalyticsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name))
        self.dir_it_path = storage.create(self.root, "direction", "ИТ-проекты")
        self.dir_personal_path = storage.create(self.root, "direction", "Личное")
        self.dir_perfume_path = storage.create(self.root, "direction", "Парфюмерия")
        self.dir_it = storage.read_record(self.dir_it_path)["id"]
        self.dir_personal = storage.read_record(self.dir_personal_path)["id"]
        self.dir_perfume = storage.read_record(self.dir_perfume_path)["id"]
        self.mcp = mcp_server.SecondBrainMCPServer(self.root)

    def _source(self, path: Path, quote: str) -> dict:
        lines = path.read_text(encoding="utf-8").splitlines()
        line = next(i + 1 for i, text in enumerate(lines) if quote in text)
        return {"path": path.relative_to(self.root).as_posix(), "line": line, "quote": quote}

    def _mcp(self, name: str, args: dict) -> dict:
        resp = self.mcp.call_tool(name, args)
        self.assertFalse(resp.get("isError"), f"MCP tool {name} failed: {resp}")
        return resp["structuredContent"]

    def _complete_task(self, task_id: str, date: str, reason: str = "Выполнено"):
        prev = self._mcp("task_manage", {"action": "schedule", "id": task_id, "field": "completed", "value": date, "actor": "manual", "reason": reason})
        self._mcp("task_manage", {
            "action": "schedule", "id": task_id, "field": "completed", "value": date,
            "actor": "manual", "reason": reason, "revision": prev["revision"],
        })

    def test_project_updates_date_range_and_archive_pruning(self):
        # Direction with August, September, and October events; archive August & September into monthly parts.
        note_lines = [
            "2026-08-05 — заказали амбру для теста.",
            "2026-08-18 — получили первую пробу кедра.",
            "2026-09-04 — утвердили базовую формулу.",
            "2026-09-20 — провели слепой тест на 5 образцах.",
            "2026-10-01 — заказали флаконы на осеннюю серию.",
            "2026-10-03 — согласовали этикетку.",
            "2026-10-05 — проверили мацерацию.",
            "2026-10-08 — утвердили коробку.",
            "2026-10-12 — передали серию на розлив.",
        ]
        note_path = storage.create(
            self.root, "note", "Журнал парфюмерии", "\n".join(note_lines) + "\n", direction=self.dir_perfume,
        )
        rev = project_updates.read_updates(self.root, self.dir_perfume)["revision"]
        for line in note_lines:
            day = line[:10]
            res = project_updates.write_update(
                self.root, self.dir_perfume, field="event", text=line, date=day,
                sources=[self._source(note_path, line)], revision=rev,
            )
            rev = res["revision"]

        preview = history_archive.rotate(self.root, self.dir_perfume, as_of="2026-10-15")
        self.assertGreaterEqual(preview["moved"], 4)
        applied = history_archive.rotate(self.root, self.dir_perfume, as_of="2026-10-15", apply=preview["revision"])
        self.assertTrue(applied["applied"])

        # Filter to September only -> hits Archive/DirectionHistory/.../2026-09-*.md, skips 2026-08 and live October.
        sept = project_updates.read_updates(
            self.root, self.dir_perfume, limit=10, start="2026-09-01", end="2026-09-30",
        )
        self.assertEqual([ev["date"] for ev in sept["events"]], ["2026-09-20", "2026-09-04"])
        self.assertTrue(all(ev.get("archiveId") and "Archive/DirectionHistory/" in ev["path"] for ev in sept["events"]))

        # Invalid range rejected cleanly.
        with self.assertRaises(ValueError):
            project_updates.read_updates(self.root, self.dir_perfume, start="2026-10-10", end="2026-10-01")

        # MCP project_updates + plan_read(action="project_updates")
        mcp_sept = self._mcp(
            "project_updates",
            {"action": "read", "id": self.dir_perfume, "start": "2026-09-01", "end": "2026-09-30", "limit": 10},
        )
        self.assertEqual([ev["date"] for ev in mcp_sept["events"]], ["2026-09-20", "2026-09-04"])
        mcp_pr = self._mcp(
            "plan_read",
            {"action": "project_updates", "id": self.dir_perfume, "start": "2026-10-05", "end": "2026-10-12", "limit": 10},
        )
        self.assertEqual([ev["date"] for ev in mcp_pr["events"]], ["2026-10-12", "2026-10-08", "2026-10-05"])

        # CLI project-updates --start --end
        parser = command_line()
        cli_out = run_cli(parser.parse_args([
            "--vault", str(self.root), "project-updates", self.dir_perfume,
            "--start", "2026-08-01", "--end", "2026-08-31", "--limit", "10",
        ]))
        self.assertEqual([ev["date"] for ev in cli_out["events"]], ["2026-08-18", "2026-08-05"])

        # HTTP GET /api/project-updates?start=...&end=...
        server, _thread = webserver.start_background(self.root, port=0)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        conn = HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        conn.request("GET", f"/api/project-updates?id={self.dir_perfume}&start=2026-09-01&end=2026-09-30&limit=10")
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(resp.status, 200)
        self.assertEqual([ev["date"] for ev in body["events"]], ["2026-09-20", "2026-09-04"])
        conn.close()

    def test_promote_to_project_end_to_end_and_idempotency(self):
        note_lines = [
            "2026-08-10 — выбрали новый биллинг-шлюз.",
            "2026-10-01 — согласовали тестовый стенд.",
            "2026-10-02 — проверили нагрузку 500 rps.",
            "2026-10-04 — закрыли баг с таймаутами.",
            "2026-10-06 — обновили алерты.",
            "2026-10-08 — подготовили чек-лист миграции.",
            "2026-10-10 — требуется план переключения шлюза.",
        ]
        note_path = storage.create(
            self.root, "note", "Протокол биллинга", "\n".join(note_lines) + "\n", direction=self.dir_it,
        )
        rev = project_updates.read_updates(self.root, self.dir_it)["revision"]
        # Create 6 dated events so 2026-08-10 rotates into Archive/DirectionHistory/
        for line in note_lines[:6]:
            res = project_updates.write_update(
                self.root, self.dir_it, field="event", text=line, date=line[:10],
                sources=[self._source(note_path, line)], revision=rev,
            )
            rev = res["revision"]
        # Add one managed desk item
        res = project_updates.write_update(
            self.root, self.dir_it, field="desk", text="Согласовать окно переключения шлюза.",
            date="2026-10-10", sources=[self._source(note_path, note_lines[6])], revision=rev,
        )
        desk_id = res["desk"][0]["entryId"]
        live_ev_id = res["events"][0]["entryId"]

        # Rotate August event into Archive/DirectionHistory/
        rot = history_archive.rotate(self.root, self.dir_it, as_of="2026-10-15")
        history_archive.rotate(self.root, self.dir_it, as_of="2026-10-15", apply=rot["revision"])
        archived_evs = list(project_updates.archived_events(self.root, self.dir_it_path, storage.read_record(self.dir_it_path)))
        self.assertEqual(len(archived_evs), 1)
        archived_ev_id = archived_evs[0]["entryId"]

        # Add a manual Obsidian desk bullet under ## На столе
        md_now = self.dir_it_path.read_text(encoding="utf-8")
        self.dir_it_path.write_text(
            md_now.replace("## На столе\n\n", "## На столе\n\n- Проверить резервный ключ доступа\n\n"),
            encoding="utf-8",
        )
        dir_rec = self._mcp("record_get", {"id": self.dir_it, "brief": True})
        stale_rev = "0" * 64

        # Stale revision -> ConflictError
        with self.assertRaises(storage.ConflictError):
            lifecycle.promote_to_project(
                self.root, self.dir_it, stale_rev, "Миграция биллинг-шлюза", entry_ids=[desk_id],
            )

        # Dry-run preview -> zero files created
        preview = self._mcp(
            "record_lifecycle",
            {
                "action": "promote_to_project",
                "id": self.dir_it,
                "revision": dir_rec["revision"],
                "title": "Миграция биллинг-шлюза",
                "entry_ids": [desk_id, live_ev_id, archived_ev_id],
                "desk_texts": ["Проверить резервный ключ доступа"],
                "summary": "Переключаем платёжный шлюз без простоя.",
                "due": "2026-11-15",
                "dry_run": True,
            },
        )
        self.assertTrue(preview["dryRun"])
        self.assertEqual(len(preview["selectedDesk"]), 2)
        self.assertEqual(len(preview["selectedEvents"]), 2)
        self.assertEqual(list((self.root / "Projects").glob("*.md")), [])

        # Live apply via MCP with close_desk_items=True
        applied = self._mcp(
            "record_lifecycle",
            {
                "action": "promote_to_project",
                "id": self.dir_it,
                "revision": dir_rec["revision"],
                "title": "Миграция биллинг-шлюза",
                "entry_ids": [desk_id, live_ev_id, archived_ev_id],
                "desk_texts": ["Проверить резервный ключ доступа"],
                "summary": "Переключаем платёжный шлюз без простоя.",
                "status": "active",
                "project_start": "2026-10-12",
                "due": "2026-11-15",
                "next_step": "Провести dry-run переключения",
                "close_desk_items": True,
                "dry_run": False,
                "request_id": "promo-billing-1",
            },
        )
        self.assertFalse(applied["dryRun"])
        self.assertEqual(applied["migratedDeskCount"], 2)
        self.assertEqual(applied["migratedEventCount"], 2)
        self.assertEqual(applied["closedDeskCount"], 2)

        proj_id = applied["project"]["id"]
        proj_updates = project_updates.read_updates(self.root, proj_id, limit=10)
        self.assertEqual(proj_updates["brief"]["text"], "Переключаем платёжный шлюз без простоя.")
        self.assertEqual(proj_updates["deskTotal"], 2)
        self.assertEqual([ev["date"] for ev in proj_updates["events"]], ["2026-10-08", "2026-08-10"])
        # Both migrated events keep verified sources
        self.assertTrue(all(ev["sources"] and ev["sources"][0]["available"] for ev in proj_updates["events"]))

        # Direction desk is now empty and has provenance event linking to the new project
        dir_after = project_updates.read_updates(self.root, self.dir_it, limit=10)
        self.assertEqual(dir_after["deskTotal"], 0)
        self.assertTrue(any("Выделен проект" in ev["text"] and "Миграция биллинг-шлюза" in ev["text"] for ev in dir_after["events"]))

        # Re-calling with the same request_id even with refreshed revision is blocked (no duplicate migration!)
        with self.assertRaises(storage.ConflictError):
            lifecycle.promote_to_project(
                self.root, self.dir_it, dir_after["revision"], "Миграция биллинг-шлюза",
                request_id="promo-billing-1",
            )

        # Vault check must report 0 issues after promotion
        report = vault_check.check_vault(self.root)
        self.assertEqual(report["issues"]["total"], 0, f"Unexpected vault_check issues: {report['issues']}")

        # Test close_desk_items=False on personal direction keeps desk item in place
        p_rev = project_updates.read_updates(self.root, self.dir_personal)["revision"]
        p_upd = project_updates.write_update(
            self.root, self.dir_personal, field="desk", text="Выбрать маршрут в горы", actor="manual", revision=p_rev,
        )
        p_desk_id = p_upd["desk"][0]["entryId"]
        p_applied = lifecycle.promote_to_project(
            self.root, self.dir_personal, p_upd["revision"], "Поход в ноябре",
            entry_ids=[p_desk_id], close_desk_items=False,
        )
        self.assertEqual(p_applied["closedDeskCount"], 0)
        self.assertEqual(project_updates.read_updates(self.root, self.dir_personal)["deskTotal"], 1)

    def test_weekly_evidence_and_period_events_digest(self):
        # Create notes for all 3 directions
        it_note = storage.create(
            self.root, "note", "ИТ протокол",
            "2026-10-08 — выкатили новый балансировщик в прод.\n"
            "2026-10-09 — закрыли аудит сетевой политики.\n"
            "2026-10-10 — пост-закрытие: уточнили лимит памяти.\n",
            direction=self.dir_it,
        )
        perf_note = storage.create(
            self.root, "note", "Парфюм протокол",
            "2026-09-10 — старое событие августа-сентября.\n"
            "2026-10-07 — утвердили формулу ветивера.\n"
            "2026-10-09 — ждём доставку флаконов.\n",
            direction=self.dir_perfume,
        )
        pers_note = storage.create(
            self.root, "note", "Личная запись",
            "2026-10-09 — прошёл плановый осмотр.\n",
            direction=self.dir_personal,
        )

        # Create IT project + plan covering IT and perfumery (NOT personal)
        it_proj_path = storage.create(self.root, "project", "Инфраструктура Q4", direction=self.dir_it)
        it_proj_id = storage.read_record(it_proj_path)["id"]

        plan_svc = planning.Planning(self.root)
        t_it = plan_svc.create_task("Проверить балансировщик", direction=self.dir_it, project=it_proj_id, due="2026-10-12")
        t_perf = plan_svc.create_task("Закупить флаконы", direction=self.dir_perfume, due="2026-10-14")
        plan = plan_svc.create_plan("Октябрь W41")
        plan_svc.add_task(plan["id"], t_it["id"])
        plan_svc.add_task(plan["id"], t_perf["id"])

        # Add pre-closure events to IT direction, IT project, Perfumery direction, and Personal direction
        rev = project_updates.read_updates(self.root, self.dir_it)["revision"]
        project_updates.write_update(
            self.root, self.dir_it, field="event", text="Выкатили новый балансировщик в прод.",
            date="2026-10-08", sources=[self._source(it_note, "2026-10-08 — выкатили новый балансировщик в прод.")],
            revision=rev,
        )
        rev_p = project_updates.read_updates(self.root, it_proj_id)["revision"]
        project_updates.write_update(
            self.root, it_proj_id, field="event", text="Закрыли аудит сетевой политики.",
            date="2026-10-09", sources=[self._source(it_note, "2026-10-09 — закрыли аудит сетевой политики.")],
            revision=rev_p,
        )
        rev_perf = project_updates.read_updates(self.root, self.dir_perfume)["revision"]
        rev_perf = project_updates.write_update(
            self.root, self.dir_perfume, field="event", text="Утвердили формулу ветивера.",
            date="2026-10-07", sources=[self._source(perf_note, "2026-10-07 — утвердили формулу ветивера.")],
            revision=rev_perf,
        )["revision"]
        project_updates.write_update(
            self.root, self.dir_perfume, field="desk", text="Дождаться доставку флаконов.",
            date="2026-10-09", sources=[self._source(perf_note, "2026-10-09 — ждём доставку флаконов.")],
            revision=rev_perf,
        )
        rev_pers = project_updates.read_updates(self.root, self.dir_personal)["revision"]
        project_updates.write_update(
            self.root, self.dir_personal, field="event", text="Прошёл плановый осмотр.",
            date="2026-10-09", sources=[self._source(pers_note, "2026-10-09 — прошёл плановый осмотр.")],
            revision=rev_pers,
        )

        # Close the plan
        cycle_svc = cycles.Cycles(self.root)
        prev = cycle_svc.preview(plan["id"])
        cycle_svc.close(plan["id"], prev["revision"])

        # Add a POST-CLOSURE event on IT direction with an in-period date (2026-10-10)
        rev_after = project_updates.read_updates(self.root, self.dir_it)["revision"]
        project_updates.write_update(
            self.root, self.dir_it, field="event", text="Уточнили лимит памяти после закрытия.",
            date="2026-10-10", sources=[self._source(it_note, "2026-10-10 — пост-закрытие: уточнили лимит памяти.")],
            revision=rev_after,
        )

        # Closed-cycle weekly evidence must include pre-closure IT dir, IT proj, and Perfumery dir events,
        # EXCLUDE post-closure IT dir event, and EXCLUDE Personal direction (not in closed plan)!
        ev_bundle = weekly_evidence.build_weekly_evidence(
            self.root, plan["id"], start="2026-10-06", end="2026-10-12",
        )
        event_texts = [f["text"] for f in ev_bundle["facts"] if f["kind"] == "event"]
        self.assertIn("Выкатили новый балансировщик в прод.", event_texts)
        self.assertIn("Закрыли аудит сетевой политики.", event_texts)
        self.assertIn("Утвердили формулу ветивера.", event_texts)
        self.assertNotIn("Уточнили лимит памяти после закрытия.", event_texts)
        self.assertNotIn("Прошёл плановый осмотр.", event_texts)
        self.assertEqual(ev_bundle["warnings"], [])

        # Rendering weekly review via MCP report_read(action="weekly_review") succeeds cleanly
        review = self._mcp(
            "report_read",
            {"action": "weekly_review", "plan_id": plan["id"], "start": "2026-10-06", "end": "2026-10-12", "limit": 20},
        )
        rendered_texts = [item["text"] for item in review["items"]]
        self.assertTrue(any("Выкатили новый балансировщик в прод." in t for t in rendered_texts))
        self.assertTrue(any("Утвердили формулу ветивера." in t for t in rendered_texts))

        # Open-period digest via MCP report_read(action="period_events") sees ALL 3 directions + post-closure + desk
        digest = self._mcp(
            "report_read",
            {
                "action": "period_events",
                "start": "2026-10-06",
                "end": "2026-10-12",
                "include_desk": True,
                "limit": 20,
            },
        )
        self.assertEqual(digest["summary"]["totalEvents"], 5)
        self.assertEqual(digest["summary"]["directionEvents"], 4)
        self.assertEqual(digest["summary"]["projectEvents"], 1)
        self.assertEqual(digest["summary"]["openDeskCount"], 1)
        self.assertEqual(len(digest["groups"]), 3)
        perf_group = next(g for g in digest["groups"] if g["directionId"] == self.dir_perfume)
        self.assertEqual(len(perf_group["desk"]), 1)
        self.assertEqual(perf_group["desk"][0]["text"], "Дождаться доставку флаконов.")

        # Filtered by direction and include_directions=False
        only_it_proj = direction_analytics.period_events(
            self.root, start="2026-10-06", end="2026-10-12",
            direction=self.dir_it, include_directions=False, include_projects=True,
        )
        self.assertEqual(only_it_proj["summary"]["totalEvents"], 1)
        self.assertEqual(only_it_proj["items"][0]["recordType"], "project")

    def test_plan_readiness_later_direction_event_signal(self):
        note = storage.create(
            self.root, "note", "Заметки готовности",
            "2026-10-05 — стартовая оценка 30%.\n"
            "2026-10-10 — закрыли критический инцидент в ИТ.\n"
            "2026-10-12 — получили концентрат бергамота.\n",
            direction=self.dir_it,
        )
        proj_path = storage.create(self.root, "project", "Проект с задачами", direction=self.dir_it)
        proj_id = storage.read_record(proj_path)["id"]

        plan_svc = planning.Planning(self.root)
        prog_svc = okr_progress.Progress(self.root)
        t_direct = plan_svc.create_task("Прямая задача ИТ", direction=self.dir_it, due="2026-10-25")
        t_proj = plan_svc.create_task("Проектная задача ИТ", direction=self.dir_it, project=proj_id, due="2026-10-25")
        t_done = plan_svc.create_task("Завершённая прямая задача", direction=self.dir_it, due="2026-10-25")
        t_unrated = plan_svc.create_task("Неоценённая задача парфюмерии", direction=self.dir_perfume, due="2026-10-25")

        # Record readiness 30% on 2026-10-05 for t_direct and t_proj; mark t_done completed
        src_init = self._source(note, "2026-10-05 — стартовая оценка 30%.")
        for t in (t_direct, t_proj):
            r = prog_svc.readiness(t["id"])
            prog_svc.set_readiness(
                t["id"], value=30, date="2026-10-05", kind="fact",
                revision=r["revision"], actor="ai", source=src_init,
            )
        self._complete_task(t_done["id"], "2026-10-06", "Завершено владельцем")

        plan = plan_svc.create_plan("План готовности")
        for t in (t_direct, t_proj, t_done, t_unrated):
            plan_svc.add_task(plan["id"], t["id"])

        # Add fresh sourced events to IT (2026-10-10) and Perfumery (2026-10-12) directions
        rev_it = project_updates.read_updates(self.root, self.dir_it)["revision"]
        project_updates.write_update(
            self.root, self.dir_it, field="event", text="Закрыли критический инцидент в ИТ.",
            date="2026-10-10", sources=[self._source(note, "2026-10-10 — закрыли критический инцидент в ИТ.")],
            revision=rev_it,
        )
        rev_perf = project_updates.read_updates(self.root, self.dir_perfume)["revision"]
        project_updates.write_update(
            self.root, self.dir_perfume, field="event", text="Получили концентрат бергамота.",
            date="2026-10-12", sources=[self._source(note, "2026-10-12 — получили концентрат бергамота.")],
            revision=rev_perf,
        )

        # Verify task read count stays == 1 (no N+1 regression!)
        calls = []
        orig_read_entries = planning.Planning.read_entries

        def spy_read_entries(self_plan, kind, wanted=None, *, on_error=None):
            calls.append(kind)
            return orig_read_entries(self_plan, kind, wanted, on_error=on_error)

        with patch.object(planning.Planning, "read_entries", spy_read_entries):
            result = plan_readiness.plan_readiness(self.root, plan["id"], review_on="2026-10-15", candidates=True)
        self.assertEqual(calls.count("task"), 1)

        by_id = {row["id"]: row for row in result["items"]}
        # t_direct -> flagged with laterDirectionEvent and full coordinates
        self.assertIn("laterDirectionEvent", by_id[t_direct["id"]]["reviewFlags"])
        self.assertEqual(by_id[t_direct["id"]]["directionEventDate"], "2026-10-10")
        self.assertEqual(by_id[t_direct["id"]]["directionEventPath"], self.dir_it_path.relative_to(self.root).as_posix())
        self.assertIn("Закрыли критический инцидент", by_id[t_direct["id"]]["directionEventText"])
        self.assertIsInstance(by_id[t_direct["id"]]["directionEventLine"], int)

        # t_proj -> NOT flagged (belongs to a project)
        self.assertNotIn("laterDirectionEvent", by_id.get(t_proj["id"], {}).get("reviewFlags", []))
        # t_done -> NOT flagged (already completed)
        self.assertNotIn("laterDirectionEvent", by_id.get(t_done["id"], {}).get("reviewFlags", []))
        # t_unrated -> both unknownValue and laterDirectionEvent
        self.assertIn("unknownValue", by_id[t_unrated["id"]]["reviewFlags"])
        self.assertIn("laterDirectionEvent", by_id[t_unrated["id"]]["reviewFlags"])
        self.assertEqual(by_id[t_unrated["id"]]["directionEventDate"], "2026-10-12")

        # Cutoff on review_on="2026-10-08" excludes 2026-10-10 direction event
        earlier = self._mcp(
            "plan_read",
            {"action": "task_readiness", "plan_id": plan["id"], "review_on": "2026-10-08", "candidates": True},
        )
        earlier_direct = next((r for r in earlier["items"] if r["id"] == t_direct["id"]), None)
        self.assertNotIn("laterDirectionEvent", (earlier_direct or {}).get("reviewFlags", []))

    def test_unpackaged_activity_separates_okr_packaged_vs_unpackaged(self):
        note = storage.create(
            self.root, "note", "Операционный журнал",
            "2026-10-04 — ускорили прогон тестов на 40%.\n"
            "2026-10-06 — разобрали внеплановый инцидент DNS.\n"
            "2026-10-07 — согласовали доступ подрядчику.\n"
            "2026-10-08 — пересобрали витрину каталога.\n"
            "2026-10-09 — проверили смету ремонта.\n",
            direction=self.dir_it,
        )
        src_kr = self._source(note, "2026-10-04 — ускорили прогон тестов на 40%.")
        src_unp = self._source(note, "2026-10-06 — разобрали внеплановый инцидент DNS.")
        src_desk = self._source(note, "2026-10-07 — согласовали доступ подрядчику.")
        src_proj = self._source(note, "2026-10-08 — пересобрали витрину каталога.")

        ctx_proj_path = storage.create(self.root, "project", "Автотесты (КР)", direction=self.dir_it)
        ctx_proj_id = storage.read_record(ctx_proj_path)["id"]
        side_proj_path = storage.create(self.root, "project", "Побочный проект витрины", direction=self.dir_it)
        side_proj_id = storage.read_record(side_proj_path)["id"]

        plan_svc = planning.Planning(self.root)
        kr_svc = okr.KeyResults(self.root)
        prog_svc = okr_progress.Progress(self.root)

        plan = plan_svc.create_plan("Q4 OKR")
        goal = kr_svc.create_objective("Ускорить релизы", plan_id=plan["id"], direction=self.dir_it)
        t_kr = plan_svc.create_task("Оптимизировать CI", direction=self.dir_it, project=ctx_proj_id, due="2026-10-20")
        t_unlinked = plan_svc.create_task("Починить алерты DNS", direction=self.dir_it, due="2026-10-15")
        kr = kr_svc.create(
            "Время прогона < 10 мин", objective_id=goal["id"], target=10, unit="мин", task_ids=[t_kr["id"]],
        )
        kr_shown = kr_svc.show(kr["id"])
        okr_links.set_connection(kr_svc, kr["id"], ctx_proj_id, kind="project", present=True, revision=kr_shown["revision"])

        # Cite src_kr on t_kr readiness -> makes src_kr packaged!
        t_kr_r = prog_svc.readiness(t_kr["id"])
        prog_svc.set_readiness(
            t_kr["id"], value=40, date="2026-10-04", kind="fact",
            revision=t_kr_r["revision"], actor="ai", source=src_kr,
        )
        # Complete both tasks in range
        for task in (t_kr, t_unlinked):
            self._complete_task(task["id"], "2026-10-09", "Выполнено")

        # IT direction events: 1 already cited by KR, 1 unpackaged, 1 closed desk, 1 open desk
        rev = project_updates.read_updates(self.root, self.dir_it)["revision"]
        rev = project_updates.write_update(
            self.root, self.dir_it, field="event", text="Ускорили прогон тестов на 40%.",
            date="2026-10-04", sources=[src_kr], revision=rev,
        )["revision"]
        rev = project_updates.write_update(
            self.root, self.dir_it, field="event", text="Разобрали внеплановый инцидент DNS.",
            date="2026-10-06", sources=[src_unp], revision=rev,
        )["revision"]
        desk_res = project_updates.write_update(
            self.root, self.dir_it, field="desk", text="Согласовать доступ подрядчику.",
            date="2026-10-07", sources=[src_desk], revision=rev,
        )
        closed_desk_id = desk_res["desk"][0]["entryId"]
        rev = project_updates.close_desk(
            self.root, self.dir_it, revision=desk_res["revision"],
            entry_id=closed_desk_id, actor="ai", date="2026-10-07", record_event=True,
        )["revision"]
        project_updates.write_update(
            self.root, self.dir_it, field="desk", text="Разобрать заявку на новый стенд.",
            actor="manual", revision=rev,
        )

        # Project events on ctx_proj (packaged -> excluded) and side_proj (unlinked -> included)
        rev_ctx = project_updates.read_updates(self.root, ctx_proj_id)["revision"]
        project_updates.write_update(
            self.root, ctx_proj_id, field="event", text="Внутренний шаг КР-проекта.",
            date="2026-10-08", sources=[src_proj], revision=rev_ctx,
        )
        rev_side = project_updates.read_updates(self.root, side_proj_id)["revision"]
        project_updates.write_update(
            self.root, side_proj_id, field="event", text="Пересобрали витрину каталога.",
            date="2026-10-08", sources=[src_proj], revision=rev_side,
        )

        # Query via MCP okr_read and plan_read
        out_okr = self._mcp(
            "okr_read",
            {"action": "unpackaged_activity", "start": "2026-10-01", "end": "2026-10-15", "direction": self.dir_it, "plan_id": plan["id"]},
        )
        out_plan = self._mcp(
            "plan_read",
            {"action": "unpackaged_activity", "start": "2026-10-01", "end": "2026-10-15", "direction": self.dir_it, "plan_id": plan["id"]},
        )
        self.assertEqual(out_okr["summary"], out_plan["summary"])
        self.assertEqual(out_okr["summary"]["packagedKrCount"], 1)
        self.assertEqual(out_okr["summary"]["packagedProjectCount"], 1)
        self.assertEqual(out_okr["summary"]["packagedTaskCount"], 1)
        self.assertEqual(out_okr["summary"]["directionEvents"], 2)  # DNS + closed desk; KR-cited excluded!
        self.assertEqual(out_okr["summary"]["unlinkedProjectEvents"], 1)  # side_proj only; ctx_proj excluded!
        self.assertEqual(out_okr["summary"]["unlinkedTasks"], 1)  # t_unlinked only; t_kr excluded!
        self.assertEqual(out_okr["summary"]["openDeskCount"], 1)

        texts = [item["text"] for item in out_okr["items"]]
        self.assertNotIn("Ускорили прогон тестов на 40%.", texts)
        self.assertIn("Разобрали внеплановый инцидент DNS.", texts)
        self.assertTrue(any(item.get("closedFromDesk") for item in out_okr["items"]))
        self.assertIn("Пересобрали витрину каталога.", texts)
        self.assertNotIn("Внутренний шаг КР-проекта.", texts)
        self.assertTrue(any(item["kind"] == "unlinked_task" and item["recordId"] == t_unlinked["id"] for item in out_okr["items"]))
        self.assertEqual(out_okr["openDesk"][0]["text"], "Разобрать заявку на новый стенд.")

    def test_person_review_packet_privacy_dates_projects_tasks_and_archived_direction_events(self):
        people_svc = People(self.root)
        # 3 originals with authentic SHA-256 content hashes:
        # 1) src_shared: has a quote with an explicit date AND an undated quote whose date comes from Sources/Arrivals
        # 2) src_undated: no date in quote, no arrival metadata -> undatedFacts
        # 3) src_secret: used ONLY for a personal observation (must never leak under personal=False!)
        shared_text = (
            "2026-10-05 — провела нагрузочный прогон платёжного контура.\n"
            "Ведёт архитектурный совет команды.\n"
        )
        undated_text = "Наставник для новых инженеров качества.\n"
        secret_text = "2026-10-07 — секретная личная заметка про перегорание.\n"

        src_shared_id = hashlib.sha256(shared_text.encode("utf-8")).hexdigest()
        src_undated_id = hashlib.sha256(undated_text.encode("utf-8")).hexdigest()
        src_secret_id = hashlib.sha256(secret_text.encode("utf-8")).hexdigest()
        src_shared = {"id": src_shared_id, "path": f"Sources/Originals/{src_shared_id}.md"}
        src_undated = {"id": src_undated_id, "path": f"Sources/Originals/{src_undated_id}.md"}
        src_secret = {"id": src_secret_id, "path": f"Sources/Originals/{src_secret_id}.md"}

        (self.root / src_shared["path"]).write_text(shared_text, encoding="utf-8")
        (self.root / "Sources/Arrivals").mkdir(parents=True, exist_ok=True)
        (self.root / f"Sources/Arrivals/{src_shared_id}.md").write_text(
            "---\nreceived_at: \"2026-10-06T09:30:00+00:00\"\n---\n",
            encoding="utf-8",
        )
        (self.root / src_undated["path"]).write_text(undated_text, encoding="utf-8")
        (self.root / src_secret["path"]).write_text(secret_text, encoding="utf-8")

        with storage.write_lock(self.root):
            person = people_svc.resolve({"name": "Елена Соколова", "aliases": ["Лена"], "new": True}, src_shared_id)
            people_svc.apply(person, src_shared, [
                {"kind": "fact", "direction": self.dir_it, "visibility": "shared", "line": 1,
                 "text": "Провела нагрузочный прогон платёжного контура"},
                {"kind": "role", "direction": self.dir_it, "visibility": "shared", "line": 2,
                 "text": "Ведёт архитектурный совет команды"},
            ])
            people_svc.apply(person, src_undated, [
                {"kind": "role", "direction": self.dir_it, "visibility": "shared", "line": 1,
                 "text": "Наставник для новых инженеров качества"},
            ])
            people_svc.apply(person, src_secret, [
                {"kind": "observation", "direction": self.dir_it, "visibility": "personal", "line": 1,
                 "text": "Личный риск перегорания (конфиденциально)"},
            ])

        # Project with matching event & task linked to KR mentioning alias "Лена"
        proj_path = storage.create(self.root, "project", "Стабильность платежей", direction=self.dir_it)
        proj_id = storage.read_record(proj_path)["id"]
        p_rev = project_updates.read_updates(self.root, proj_id)["revision"]
        project_updates.write_update(
            self.root, proj_id, field="event", text="Зафиксирован отчёт по нагрузке (Елена Соколова).",
            date="2026-10-05",
            sources=[{"path": src_shared["path"], "line": 1, "quote": "2026-10-05 — провела нагрузочный прогон платёжного контура."}],
            revision=p_rev,
        )

        plan_svc = planning.Planning(self.root)
        kr_svc = okr.KeyResults(self.root)
        plan = plan_svc.create_plan("Q4 Команда")
        goal = kr_svc.create_objective("Надёжность", plan_id=plan["id"], direction=self.dir_it)
        task = plan_svc.create_task("Лена: внедрить нагрузочные прогоны", direction=self.dir_it, project=proj_id, due="2026-10-20")
        kr = kr_svc.create("SLA 99.95%", objective_id=goal["id"], target=99.95, unit="%", task_ids=[task["id"]])

        # Direction events:
        # - Archived event in Archive/DirectionHistory/ mentioning surname "Соколова"
        # - Live event citing src_shared (matchKind == "source_id") WITHOUT naming her
        # - Live event citing ONLY src_secret WITHOUT naming her (MUST NOT match under personal=False!)
        filler_note = storage.create(
            self.root, "note", "События направления",
            "2026-08-12 — Соколова оптимизировала стенд для тестов.\n"
            "2026-10-01 — шаг 1.\n2026-10-02 — шаг 2.\n2026-10-03 — шаг 3.\n"
            "2026-10-04 — шаг 4.\n2026-10-08 — шаг 5.\n",
            direction=self.dir_it,
        )
        d_rev = project_updates.read_updates(self.root, self.dir_it)["revision"]
        for line in filler_note.read_text(encoding="utf-8").splitlines():
            if not line.startswith("2026-"):
                continue
            d_rev = project_updates.write_update(
                self.root, self.dir_it, field="event", text=line, date=line[:10],
                sources=[self._source(filler_note, line)], revision=d_rev,
            )["revision"]
        # Rotate August event into Archive/DirectionHistory/
        rot = history_archive.rotate(self.root, self.dir_it, as_of="2026-10-15")
        history_archive.rotate(self.root, self.dir_it, as_of="2026-10-15", apply=rot["revision"])
        d_rev = project_updates.read_updates(self.root, self.dir_it)["revision"]

        d_rev = project_updates.write_update(
            self.root, self.dir_it, field="event", text="Подтверждён нагрузочный стенд платёжного контура.",
            date="2026-10-05",
            sources=[{"path": src_shared["path"], "line": 1, "quote": "2026-10-05 — провела нагрузочный прогон платёжного контура."}],
            revision=d_rev,
        )["revision"]
        project_updates.write_update(
            self.root, self.dir_it, field="event", text="Обсудили нагрузку внутри команды.",
            date="2026-10-07",
            sources=[{"path": src_secret["path"], "line": 1, "quote": "2026-10-07 — секретная личная заметка про перегорание."}],
            revision=d_rev,
        )

        # Default personal=False via MCP people_read(action="review_packet")
        pkt = self._mcp(
            "people_read",
            {"action": "review_packet", "id": person["id"], "start": "2026-08-01", "end": "2026-10-15"},
        )
        self.assertFalse(pkt["personalIncluded"])
        serialized = json.dumps(pkt, ensure_ascii=False)
        self.assertNotIn("перегорания", serialized)
        self.assertNotIn("Обсудили нагрузку внутри команды.", serialized)  # personal sourceId must NOT leak!

        # Dated facts: quote-dated (2026-10-05) + arrival-dated (2026-10-06), plus 1 undated fact
        by_basis = {f["dateBasis"]: f for f in pkt["facts"]}
        self.assertEqual(by_basis["quote"]["date"], "2026-10-05")
        self.assertEqual(by_basis["arrival"]["date"], "2026-10-06")
        self.assertEqual(len(pkt["undatedFacts"]), 1)
        self.assertIn("Наставник", pkt["undatedFacts"][0]["text"])

        # Matched project & task with KR link
        self.assertEqual([p["id"] for p in pkt["projects"]], [proj_id])
        self.assertEqual([t["id"] for t in pkt["tasks"]], [task["id"]])
        self.assertEqual(pkt["tasks"][0]["keyResults"][0]["id"], kr["id"])

        # Direction events: both live source_id match AND archived mention match!
        match_kinds = {(e["matchKind"], e["date"]) for e in pkt["directionEvents"]}
        self.assertIn(("source_id", "2026-10-05"), match_kinds)
        self.assertIn(("mention", "2026-08-12"), match_kinds)
        archived_hit = next(e for e in pkt["directionEvents"] if e["date"] == "2026-08-12")
        self.assertIn("Archive/DirectionHistory/", archived_hit["path"])

        # Explicit personal=True includes the personal observation
        pkt_priv = self._mcp(
            "people_read",
            {"action": "review_packet", "id": person["id"], "start": "2026-08-01", "end": "2026-10-15", "personal": True},
        )
        self.assertTrue(pkt_priv["personalIncluded"])
        self.assertTrue(any(f["visibility"] == "personal" for f in pkt_priv["facts"]))


if __name__ == "__main__":
    unittest.main()
