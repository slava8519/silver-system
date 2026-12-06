from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest

from second_brain import (
    archive_reader,
    attention,
    batch,
    direction_overview,
    history_archive,
    lifecycle,
    mcp_server,
    project_updates,
    report_sources,
    routing,
    search,
    state_migrate,
    state_store,
    storage,
    vault_check,
    workspace,
)
from second_brain.query import WorkspaceQuery
from second_brain import webserver


class DirectionWorkspaceStage2Tests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name))
        self.dir_it_path = storage.create(self.root, "direction", "ИТ-операции")
        self.dir_personal_path = storage.create(self.root, "direction", "Личное")
        self.dir_perfume_path = storage.create(self.root, "direction", "Парфюмерия")
        self.dir_it = storage.read_record(self.dir_it_path)["id"]
        self.dir_personal = storage.read_record(self.dir_personal_path)["id"]
        self.dir_perfume = storage.read_record(self.dir_perfume_path)["id"]

    def _source(self, path, quote):
        lines = path.read_text(encoding="utf-8").splitlines()
        line = next(i + 1 for i, text in enumerate(lines) if quote in text)
        return {"path": path.relative_to(self.root).as_posix(), "line": line, "quote": quote}

    def test_compact_entries_hybrid_desk_and_close_desk_on_directions_and_projects(self):
        note_path = storage.create(
            self.root, "note", "Заметки парфюмерии",
            "2026-12-01 — согласовали поставку кедра.\n2026-12-02 — ждём счёт от поставщика флаконов.\n",
            direction=self.dir_perfume,
        )
        src1 = self._source(note_path, "2026-12-01 — согласовали поставку кедра.")
        src2 = self._source(note_path, "2026-12-02 — ждём счёт от поставщика флаконов.")

        rev = project_updates.read_updates(self.root, self.dir_perfume)["revision"]
        res = project_updates.write_update(
            self.root, self.dir_perfume, field="brief", text="Готовим зимнюю партию кедра.",
            sources=[src1], revision=rev,
        )
        res = project_updates.write_update(
            self.root, self.dir_perfume, field="desk", text="Получить счёт на флаконы.",
            date="2026-12-02", sources=[src2], revision=res["revision"],
        )
        res = project_updates.write_update(
            self.root, self.dir_perfume, field="event", text="Согласована поставка кедра.",
            date="2026-12-01", sources=[src1], revision=res["revision"],
        )

        # Pure CommonMark: zero HTML comments in Markdown; entry metadata lives in Settings/State/.
        md_text = self.dir_perfume_path.read_text(encoding="utf-8")
        self.assertNotIn("<!--", md_text)
        entries_map = state_store.read_state(self.root, "direction", self.dir_perfume)["entries"]
        self.assertTrue(any(k.startswith("br_") for k in entries_map))
        self.assertTrue(any(k.startswith("dk_") for k in entries_map))
        self.assertTrue(any(k.startswith("ev_") for k in entries_map))
        self.assertIn("## На столе", md_text)

        # State JSON stores entries cleanly.
        state = state_store.read_state(self.root, "direction", self.dir_perfume)
        self.assertEqual(len(state["entries"]), 3)
        desk_id = res["desk"][0]["entryId"]
        self.assertTrue(desk_id.startswith("dk_"))

        # Add manual Obsidian bullets directly under ## На столе alongside the managed item.
        self.dir_perfume_path.write_text(
            md_text.replace("## На столе\n\n", "## На столе\n\n- Проверить блоттеры дома\n- Заказать пипетки\n\n"),
            encoding="utf-8",
        )
        read = project_updates.read_updates(self.root, self.dir_perfume)
        self.assertEqual(read["deskTotal"], 3)
        self.assertEqual(
            [(item["text"], item["manual"]) for item in read["desk"]],
            [
                ("Проверить блоттеры дома", True),
                ("Заказать пипетки", True),
                ("Получить счёт на флаконы.", False),
            ],
        )

        # Close managed desk item -> removed from desk, logged as event, entryId pruned from JSON.
        closed = project_updates.close_desk(
            self.root, self.dir_perfume, revision=read["revision"],
            entry_id=desk_id, actor="manual", resolution="Счёт на флаконы получен и оплачен.",
            date="2026-12-03", record_event=True,
        )
        self.assertEqual(closed["deskTotal"], 2)
        self.assertEqual(closed["events"][0]["text"], "Счёт на флаконы получен и оплачен.")
        state_after = state_store.read_state(self.root, "direction", self.dir_perfume)
        self.assertNotIn(desk_id, state_after["entries"])

        # Close manual Obsidian bullet without logging an event.
        dropped = project_updates.close_desk(
            self.root, self.dir_perfume, revision=closed["revision"],
            text="Заказать пипетки", actor="manual", record_event=False,
        )
        self.assertEqual([item["text"] for item in dropped["desk"]], ["Проверить блоттеры дома"])
        self.assertEqual(len(dropped["events"]), len(closed["events"]))

        # Hand-editing a compact entry prose line flips it to manual and clears sources.
        md_now = self.dir_perfume_path.read_text(encoding="utf-8")
        self.dir_perfume_path.write_text(
            md_now.replace("Готовим зимнюю партию кедра.", "Владелец переписал сводку вручную."),
            encoding="utf-8",
        )
        edited = project_updates.read_updates(self.root, self.dir_perfume)
        self.assertTrue(edited["brief"]["manual"])
        self.assertEqual(edited["brief"]["sources"], [])

        # Direction overview exposes own brief, desk, deskCount, and events without duplicating footers.
        ov = direction_overview.direction_overview(self.root, direction=self.dir_perfume)["items"][0]
        self.assertEqual(ov["briefs"][0]["text"], "Владелец переписал сводку вручную.")
        self.assertEqual(ov["deskCount"], 1)
        self.assertEqual(ov["desk"][0]["text"], "Проверить блоттеры дома")
        self.assertEqual(ov["latest"]["text"], "Счёт на флаконы получен и оплачен.")
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

    def test_inbox_routing_directly_to_direction_and_project_null_alias(self):
        rt = routing.Routing(self.root)
        # Reject summary without event on direction_fields.
        with self.assertRaises(ValueError):
            rt.save_rule({
                "direction": self.dir_it,
                "instructions": "Вести операционку напрямую в направлении.",
                "direction_fields": ["summary"],
                "expected_revision": None,
            })

        rule = rt.save_rule({
            "direction": self.dir_it,
            "instructions": "Вести события, стол и следующий шаг напрямую в направлении.",
            "direction_fields": ["event", "summary", "desk", "next_step"],
            "expected_revision": None,
        })
        self.assertEqual(rule["direction_fields"], ["event", "summary", "desk", "next_step"])

        inbox_file = self.root / "Inbox" / "ops.md"
        inbox_file.write_text(
            "2026-12-04 обновили сертификаты на шлюзе.\n"
            "Нужно перенести алерты на новый канал.\n"
            "Следующий шаг — провести учения по отказу.\n"
            "2026-12-05 согласовали окно профилактики.\n",
            encoding="utf-8",
        )
        b = batch.Batch(self.root)
        pending_item, = b.pending()
        dir_rev = workspace.Workspace(self.root).get_record(self.dir_it, current=True)["revision"]

        # Chain direction_event, direction_desk, direction (next_step), and project_event(project=None) in one batch!
        plan = {
            "path": pending_item["path"],
            "revision": pending_item["revision"],
            "actions": [
                {
                    "kind": "direction_event",
                    "direction": self.dir_it,
                    "rule_revision": rule["revision"],
                    "expected_revision": dir_rev,
                    "line": 1,
                    "quote": "2026-12-04 обновили сертификаты на шлюзе.",
                    "date": "2026-12-04",
                    "text": "Обновлены сертификаты шлюза.",
                    "summary": "Шлюз работает на новых сертификатах.",
                },
                {
                    "kind": "direction_desk",
                    "direction": self.dir_it,
                    "rule_revision": rule["revision"],
                    "expected_revision": dir_rev,
                    "line": 2,
                    "quote": "Нужно перенести алерты на новый канал.",
                    "text": "Перенести алерты на новый канал.",
                },
                {
                    "kind": "direction",
                    "direction": self.dir_it,
                    "rule_revision": rule["revision"],
                    "expected_revision": dir_rev,
                    "field": "next_step",
                    "value": "провести учения по отказу",
                    "line": 3,
                    "quote": "Следующий шаг — провести учения по отказу.",
                },
                {
                    "kind": "project_event",
                    "direction": self.dir_it,
                    "project": None,
                    "rule_revision": rule["revision"],
                    "expected_revision": dir_rev,
                    "line": 4,
                    "quote": "2026-12-05 согласовали окно профилактики.",
                    "date": "2026-12-05",
                    "text": "Согласовано окно профилактики.",
                },
            ],
        }
        applied = b.apply(plan)
        self.assertEqual(len(applied["triage"]), 0)
        self.assertEqual(
            [step["kind"] for step in applied["applied"]],
            ["direction_event", "direction_desk", "direction", "direction_event"],
        )

        # Replay idempotency: applying the exact same plan again returns the same steps without duplicates.
        replayed = b.apply(plan)
        self.assertEqual(len(replayed["applied"]), 4)

        updates = project_updates.read_updates(self.root, self.dir_it)
        self.assertEqual(updates["brief"]["text"], "Шлюз работает на новых сертификатах.")
        self.assertEqual([item["text"] for item in updates["desk"]], ["Перенести алерты на новый канал."])
        self.assertEqual(updates["total"], 2)
        card = workspace.Workspace(self.root).get_record(self.dir_it, current=True)
        self.assertEqual(card["nextStep"], "провести учения по отказу")

        # Disallowed direction field (status) or disabled desk permission falls back to triage.
        rule_no_desk = rt.save_rule({
            "direction": self.dir_it,
            "instructions": rule["instructions"],
            "direction_fields": ["event"],
            "expected_revision": rule["revision"],
        })
        inbox_file2 = self.root / "Inbox" / "ops2.md"
        inbox_file2.write_text("Статус — активно.\nПоставить задачу на стол.\n", encoding="utf-8")
        pending2 = next(item for item in b.pending() if item["path"] == "Inbox/ops2.md")
        res2 = b.apply({
            "path": pending2["path"],
            "revision": pending2["revision"],
            "actions": [
                {
                    "kind": "direction",
                    "direction": self.dir_it,
                    "rule_revision": rule_no_desk["revision"],
                    "expected_revision": card["revision"],
                    "field": "status",
                    "value": "активно",
                    "line": 1,
                    "quote": "Статус — активно.",
                },
                {
                    "kind": "direction_desk",
                    "direction": self.dir_it,
                    "rule_revision": rule_no_desk["revision"],
                    "expected_revision": card["revision"],
                    "line": 2,
                    "quote": "Поставить задачу на стол.",
                },
            ],
        })
        self.assertEqual(len(res2["applied"]), 0)
        self.assertEqual(len(res2["triage"]), 2)
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

    def test_monthly_rolling_direction_archive_auto_archive_search_citations_and_attention(self):
        # Create 14 events in the same recent window (within 14 days of 2026-12-20) to trigger cap=12,
        # plus 2 older events (>14 days old) in November to verify monthly splitting and two rotations in one month.
        note = storage.create(
            self.root, "note", "Журнал событий ИТ",
            "\n".join(
                [
                    "2026-11-05 — ноябрьский релиз Альфа.",
                    "2026-11-10 — ноябрьский релиз Бета.",
                    *(f"2026-12-{day:02d} — декабрьское событие {day}." for day in range(7, 21)),
                ]
            ) + "\n",
            direction=self.dir_it,
        )
        rev = project_updates.read_updates(self.root, self.dir_it)["revision"]
        # First add 2 November events + 12 December events (7..18) = 14 events total.
        for day_str, text in [
            ("2026-11-05", "ноябрьский релиз Альфа."),
            ("2026-11-10", "ноябрьский релиз Бета."),
            *((f"2026-12-{d:02d}", f"декабрьское событие {d}.") for d in range(7, 19)),
        ]:
            quote = f"{day_str} — {text}"
            res = project_updates.write_update(
                self.root, self.dir_it, field="event", text=text, date=day_str,
                sources=[self._source(note, quote)], revision=rev,
            )
            rev = res["revision"]

        # Capture a citation to an event BEFORE rotation to test post-rotation citation survival.
        hits_before = search.search(self.root, "Альфа", record_id=self.dir_it, history=True)
        self.assertEqual(len(hits_before), 1)
        dir_rec = storage.read_record(self.dir_it_path, include_raw=True)
        from second_brain.citations import source_fragment
        frag_before = source_fragment(self.root, self.dir_it_path, dir_rec, hits_before[0]["start"])
        saved_citation = {
            "id": self.dir_it,
            "line": hits_before[0]["start"],
            "ref": frag_before["ref"],
            "section": frag_before["section"],
        }
        verified_report_src = report_sources.verify(self.root, [{
            "path": self.dir_it_path.relative_to(self.root).as_posix(),
            "line": hits_before[0]["start"],
            "quote": "ноябрьский релиз Альфа.",
        }])

        # Attention widget detects that the direction needs archiving (>12 live events).
        att_before = attention.overview_attention(self.root)
        self.assertEqual(att_before["directionsNeedArchive"], 1)
        self.assertEqual(att_before["archiveDirectionId"], self.dir_it)

        # First rotation via auto_archive=True at 2026-12-18: archives the 2 November events (>14d old).
        rot1 = history_archive.rotate(self.root, self.dir_it, as_of="2026-12-18", auto_archive=True)
        self.assertTrue(rot1["applied"])
        self.assertEqual(rot1["moved"], 2)
        self.assertEqual(rot1["archives"][0]["period"], "2026-11")
        self.assertTrue(rot1["archives"][0]["path"].startswith(f"Archive/DirectionHistory/{self.dir_it}/2026-11-"))

        # Add 2 more December events (19, 20) -> 14 events in December (all within 14d), so cap=12 archives 2 oldest!
        rev = project_updates.read_updates(self.root, self.dir_it)["revision"]
        for d in (19, 20):
            quote = f"2026-12-{d:02d} — декабрьское событие {d}."
            res = project_updates.write_update(
                self.root, self.dir_it, field="event", text=f"декабрьское событие {d}.",
                date=f"2026-12-{d:02d}", sources=[self._source(note, quote)], revision=rev,
            )
            rev = res["revision"]

        rot2 = history_archive.rotate(self.root, self.dir_it, as_of="2026-12-20", auto_archive=True)
        self.assertTrue(rot2["applied"])
        self.assertEqual(rot2["moved"], 2)
        self.assertEqual(rot2["archives"][0]["period"], "2026-12")

        # Trigger a SECOND rotation in the SAME month (2026-12) by adding 1 more event -> second immutable 2026-12 part!
        note2 = storage.create(self.root, "note", "Ещё событие", "2026-12-21 — финальный релиз декабря.\n", direction=self.dir_it)
        rev = project_updates.read_updates(self.root, self.dir_it)["revision"]
        project_updates.write_update(
            self.root, self.dir_it, field="event", text="финальный релиз декабря.",
            date="2026-12-21", sources=[self._source(note2, "2026-12-21 — финальный релиз декабря.")], revision=rev,
        )
        rot3 = history_archive.rotate(self.root, self.dir_it, as_of="2026-12-21", auto_archive=True)
        self.assertTrue(rot3["applied"])
        self.assertEqual(rot3["moved"], 1)
        self.assertEqual(rot3["archives"][0]["period"], "2026-12")
        self.assertNotEqual(rot2["archives"][0]["path"], rot3["archives"][0]["path"])

        # Live Settings/State entries were pruned down to 12 live events; archives are autonomous!
        live_entries = state_store.read_state(self.root, "direction", self.dir_it)["entries"]
        self.assertEqual(len(live_entries), 12)
        all_updates = project_updates.read_updates(self.root, self.dir_it, limit=20)
        self.assertEqual(all_updates["total"], 17)
        self.assertEqual(len(all_updates["archives"]), 3)
        self.assertTrue(all(a["period"] in ("2026-11", "2026-12") for a in all_updates["archives"]))

        # Archived direction history is searchable and citations survive rotation!
        hits_after = search.search(self.root, "Альфа", record_id=self.dir_it, history=True)
        self.assertEqual(len(hits_after), 1)
        self.assertTrue(hits_after[0]["path"].startswith(f"Archive/DirectionHistory/{self.dir_it}/2026-11-"))

        unified = search.unified_search(
            self.root, "декабрьское событие 7", scopes=["direction_history"], direction=self.dir_it
        )
        self.assertGreaterEqual(len(unified), 1)
        self.assertEqual(unified[0]["type"], "direction_history")
        self.assertIn("декабрьское событие 7", unified[0]["text"])
        self.assertTrue(all(hit["type"] == "direction_history" for hit in unified))

        opened_rec, opened_frag = WorkspaceQuery(self.root).open_citation(saved_citation)
        self.assertEqual(opened_rec["type"], "direction_history")
        self.assertIn("ноябрьский релиз Альфа.", " ".join(l["text"] for l in opened_frag["lines"]))

        resolved_report = report_sources.resolve(self.root, verified_report_src[0], "")
        self.assertTrue(resolved_report["available"])
        self.assertTrue(resolved_report["path"].startswith(f"Archive/DirectionHistory/{self.dir_it}/2026-11-"))

        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

    def test_lifecycle_rename_and_legacy_entry_migration_keep_integrity(self):
        note_path = storage.create(
            self.root, "note", "Исходная заметка", "2026-12-04 — проверили переименование.\n",
            direction=self.dir_personal,
        )
        note_rec = storage.read_record(note_path)
        src = self._source(note_path, "2026-12-04 — проверили переименование.")
        rev = project_updates.read_updates(self.root, self.dir_personal)["revision"]
        project_updates.write_update(
            self.root, self.dir_personal, field="event", text="Переименование проверено.",
            date="2026-12-04", sources=[src], revision=rev,
        )

        # find_references detects compact entries JSON citation.
        refs = lifecycle.find_references(self.root, note_rec["id"])
        self.assertEqual(len(refs), 1)
        self.assertIn("source citation", refs[0]["reason"])

        # Renaming the cited note updates Settings/State path WITHOUT invalidating compact digest!
        renamed = lifecycle.rename_record(self.root, note_rec["id"], note_rec["revision"], "Переименованная заметка")
        after = project_updates.read_updates(self.root, self.dir_personal)
        self.assertFalse(after["events"][0]["manual"])
        self.assertTrue(after["events"][0]["sources"][0]["available"])
        self.assertEqual(after["events"][0]["sources"][0]["path"], renamed["to"])
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

        # Legacy <!-- brain-project-entry --> block migrates cleanly to compact format on strip_markdown=True.
        proj_path = storage.create(self.root, "project", "Наследие", direction=self.dir_it)
        proj_rec = storage.read_record(proj_path)
        footer = f"2026-12-04 · [Источник, строка {src['line']}](../{renamed['to']})"
        verified_src = project_updates._source(self.root, {
            "path": renamed["to"], "line": src["line"], "quote": src["quote"],
        })
        # Real legacy <!-- brain-project-entry --> metadata omits "field" (inferred from section heading).
        legacy_meta = {
            "author": "ai",
            "updated": "2026-12-04T10:00:00+00:00",
            "date": "2026-12-04",
            "sources": [verified_src],
            "digest": project_updates._digest("Старое событие.\0" + footer),
        }
        legacy_block = (
            "\n## Последнее\n\n"
            f"<!-- brain-project-entry: {storage.comment_json(legacy_meta)} -->\n"
            "Старое событие.\n"
            "<!-- brain-project-links -->\n"
            f"{footer}\n"
            "<!-- /brain-project-entry -->\n"
            "<!-- /brain-project-section -->\n"
        )
        proj_path.write_text(proj_path.read_text(encoding="utf-8") + legacy_block, encoding="utf-8")

        dry = state_migrate.migrate_state(self.root, apply=False, strip_markdown=True)
        self.assertEqual(dry["markersByDomain"]["entries"], 2)
        applied = state_migrate.migrate_state(self.root, apply=True, strip_markdown=True)
        self.assertEqual(applied["markersByDomain"]["entries"], 2)
        proj_md = proj_path.read_text(encoding="utf-8")
        self.assertNotIn("<!--", proj_md)
        self.assertTrue(any(k.startswith("ev_") for k in state_store.read_state(self.root, "project", proj_rec["id"])["entries"]))
        migrated_read = project_updates.read_updates(self.root, proj_rec["id"])
        self.assertEqual(migrated_read["events"][0]["text"], "Старое событие.")
        self.assertFalse(migrated_read["events"][0]["manual"])
        self.assertTrue(migrated_read["events"][0]["sources"][0]["available"])
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

    def test_mcp_and_http_stream_desk_and_direction_workspace(self):
        server = mcp_server.SecondBrainMCPServer(self.root)
        rec = server.call_tool("record_get", {"id": self.dir_personal, "brief": True})["structuredContent"]
        self.assertIn("projectUpdates", rec)

        # MCP write desk + close_desk + save_rule(direction_fields)
        w = server.call_tool("project_updates", {
            "action": "write",
            "id": self.dir_personal,
            "field": "desk",
            "text": "Записаться к стоматологу.",
            "actor": "manual",
            "revision": rec["revision"],
        })
        self.assertFalse(w["isError"])
        desk_id = w["structuredContent"]["desk"][0]["entryId"]

        c = server.call_tool("project_updates", {
            "action": "close_desk",
            "id": self.dir_personal,
            "revision": w["structuredContent"]["revision"],
            "entry_id": desk_id,
            "actor": "manual",
            "resolution": "Запись на вторник оформлена.",
            "record_event": True,
        })
        self.assertFalse(c["isError"])
        self.assertEqual(c["structuredContent"]["deskTotal"], 0)
        self.assertEqual(c["structuredContent"]["events"][0]["text"], "Запись на вторник оформлена.")

        r = server.call_tool("inbox_manage", {
            "action": "save_rule",
            "direction": self.dir_personal,
            "instructions": "Личные дела класть на стол и в события.",
            "direction_fields": ["event", "desk"],
            "revision": None,
        })
        self.assertFalse(r["isError"])
        self.assertEqual(r["structuredContent"]["direction_fields"], ["event", "desk"])

        # HTTP /api/stream/desk + /api/project-brief on a direction
        httpd, _thread = webserver.start_background(self.root, port=0)
        self.addCleanup(httpd.shutdown)
        self.addCleanup(httpd.server_close)
        port = httpd.server_address[1]

        def request(method, path, payload=None):
            conn = HTTPConnection("127.0.0.1", port, timeout=10)
            headers = {"Origin": f"http://127.0.0.1:{port}"}
            body = None
            if payload is not None:
                headers["Content-Type"] = "application/json"
                body = json.dumps(payload).encode("utf-8")
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            conn.close()
            return resp.status, json.loads(raw)

        st, detail = request("GET", f"/api/record?id={self.dir_personal}&view=current")
        self.assertEqual(st, 200)
        self.assertIn("projectUpdates", detail)

        st, added = request("POST", "/api/stream/desk", {
            "action": "add", "id": self.dir_personal, "revision": detail["revision"], "text": "Купить билеты.",
        })
        self.assertEqual(st, 200)
        self.assertEqual(added["deskTotal"], 1)

        st, briefed = request("POST", "/api/project-brief", {
            "id": self.dir_personal, "revision": added["revision"], "text": "Планируем поездку.",
        })
        self.assertEqual(st, 200)
        self.assertEqual(briefed["brief"]["text"], "Планируем поездку.")

        st, closed = request("POST", "/api/stream/desk", {
            "action": "close", "id": self.dir_personal, "revision": briefed["revision"],
            "entryId": added["desk"][0]["entryId"], "recordEvent": False,
        })
        self.assertEqual(st, 200)
        self.assertEqual(closed["deskTotal"], 0)
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)


if __name__ == "__main__":
    unittest.main()
