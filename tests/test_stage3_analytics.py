from http.client import HTTPConnection
import json
from second_brain.interfaces.web import webserver
from second_brain.core import storage
from second_brain.vault import api as history_archive
from second_brain.vault import api as lifecycle
from second_brain.vault import api as vault_check
from second_brain.__main__ import command_line, run as run_cli
from second_brain.projects import api as project_updates

if __package__:
    from .stage3_analytics_fixture import Stage3AnalyticsFixture
else:
    from stage3_analytics_fixture import Stage3AnalyticsFixture


class Stage3AnalyticsTests(Stage3AnalyticsFixture):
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
