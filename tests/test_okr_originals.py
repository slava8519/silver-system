"""Measurements from Inbox originals must retain their evidence through both OKR journals."""

from __future__ import annotations

from pathlib import Path
import tempfile
from typing import Any
import unittest

from second_brain.core import citations, state_store, storage
from second_brain.inbox.api import Batch, Inbox
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Cycles, Planning
from second_brain.vault.api import check_vault


DAY = "2026-01-03"
Row = dict[str, Any]


class OriginalMeasurementTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize((Path(tmp.name) / "Vault").resolve())
        self.plan = Planning(self.root).create_plan("Проверка квартала")["id"]
        self.service = KeyResults(self.root)
        self.incoming = "Inbox/transcript.txt"

    def archive(self, *lines: str, actions: list[Row] | None = None) -> Row:
        (self.root / self.incoming).write_bytes("\r\n".join(lines).encode("utf-8-sig"))
        return Batch(self.root).apply({
            "path": self.incoming, "revision": Inbox(self.root).preview(self.incoming)["revision"],
            "actions": actions or [{"kind": "context", "line": i, "quote": s} for i, s in enumerate(lines, 1)],
        })["source"]

    def result(self, area: str = "ИТ-проекты", unit: str = "%", baseline: Row | None = None) -> Row:
        self.area = storage.read_record(storage.create(self.root, "direction", area))["id"]
        objective = self.service.create_objective("Сверить замеры", plan_id=self.plan, direction=self.area)
        kr = self.service.create("КР 1.3", objective_id=objective["id"], unit=unit, target=5)
        for title, options in (("Основной", dict(kind="numeric", operator=">=", primary=True, baseline=baseline)),
                               ("Дополнительный", dict(kind="numeric", operator=">=", unit=unit, target=4)),
                               ("Повторяемость", dict(kind="boolean"))):
            kr = self.service.add_criterion(kr["id"], title=title, request_id=title, revision=kr["revision"], **options)
        return kr

    def observe(self, kr: Row, index: int, value: int | bool, source: Row, day: str = DAY, **kwargs: Any) -> Row:
        return self.service.observe_criterion(kr["id"], kr["criteria"][index]["id"], value=value, source=source,
                                              date=day, revision=kr["revision"], **kwargs)

    def state(self, kr: Row) -> list[tuple[bytes, int]]:
        files = [self.root / kr["path"], state_store.state_path(self.root, "key_result", kr["id"])]
        return [(p.read_bytes(), p.stat().st_mtime_ns) for p in files]

    def test_primary_secondary_baseline_and_boolean_reopen_in_three_directions(self) -> None:
        for area, unit in (("ИТ-проекты", "прогонов"), ("Личное", "занятий"), ("Парфюмерия", "проб")):
            with self.subTest(area=area):
                quote = f"4 из 6 {unit}"
                line = f"{DAY}. Выполнено {quote}. Посторонняя фраза."
                original = self.archive(f"2026-01-01. База 1 {unit}.", line, f"{DAY}. Повторяемость — да.")
                proof = {**original, "line": 2, "quote": quote, "ref": citations.line_ref(line)}
                base = {"date": "2026-01-01", "value": 1, "source": {**original, "line": 1}}
                kr = self.result(area, unit, base)
                for index in (0, 1):
                    saved = self.observe(kr, index, 4, proof)
                    after = self.state(saved)
                    self.assertEqual(self.observe(kr, index, 4, proof), saved)
                    self.assertEqual(self.state(saved), after)
                    kr = saved
                saved = self.observe(kr, 2, True, {**original, "line": 3, "quote": "Повторяемость — да."})
                fresh = KeyResults(self.root).show(kr["id"])
                self.assertEqual(saved, fresh)
                primary, secondary, boolean = fresh["criteria"]
                self.assertEqual(primary["history"], fresh["history"])
                self.assertEqual(secondary["history"], primary["history"])
                self.assertEqual([x["met"] for x in fresh["criteria"]], [False, True, True])
                self.assertIsNone(boolean["resolution"])
                self.assertEqual(primary["baseline"]["source"]["id"], original["id"])
                self.assertEqual(fresh["measurement"]["source"],
                                 {**proof, "href": f'/original/{original["id"]}?start=2'})
                self.assertNotIn("Посторонняя", str(fresh))
        self.assertEqual(check_vault(self.root)["status"], "ok")

    def test_literal_span_disambiguates_multiple_numbers_regardless_of_prose(self) -> None:
        kr = self.result("Парфюмерия")
        line1 = f"{DAY}. Оценка готовности 70%. Измерено 42%."
        original = self.archive(line1, f"{DAY}. 70% — предварительная оценка.", f"{DAY}. Estimated 70%.")
        span_70 = [line1.index("70%"), line1.index("70%") + 3]
        span_42 = [line1.index("42%"), line1.index("42%") + 3]
        before = self.state(kr)
        for value, src, span in (
            (70, {**original, "line": 1, "quote": line1}, span_42),
            (42, {**original, "line": 1, "quote": line1}, span_70),
            (20, {**original, "line": 1, "quote": line1}, [0, 4]),
            (7, {**original, "line": 2, "quote": "70%"}, [0, 1]),
            (2, {**original, "line": 1, "quote": "42%"}, [1, 3]),
        ):
            with self.assertRaises(ValueError):
                self.observe(kr, 0, value, src, literal_span=span)
        self.assertEqual(self.state(kr), before)
        kr = self.observe(kr, 0, 42, {**original, "line": 1, "quote": line1}, literal_span=span_42)
        self.assertEqual(kr["criteria"][0]["measurement"]["value"], "42")
        kr = self.observe(kr, 1, 70, {**original, "line": 1, "quote": line1}, literal_span=span_70)
        self.assertEqual(kr["criteria"][1]["measurement"]["value"], "70")
        kr = self.observe(kr, 1, 70, {**original, "line": 3, "quote": "70%"})
        self.assertEqual(kr["criteria"][1]["measurement"]["value"], "70")

    def test_refusals_do_not_change_either_journal_or_markdown(self) -> None:
        kr = self.result()
        original = self.archive("Встреча", f"{DAY}. Цель 95%. Измерено 20%.", f"{DAY}. Повторяемость — нет.",
                                "Код 12025-01-03: 20%.")
        proof = {**original, "line": 2, "quote": "20%"}
        before = self.state(kr)
        for index, baseline in ((0, False), (1, False), (1, True)):
            for day, value, changes in (
                ("2026-01-02", 20, {}), ("2999-01-01", 20, {}), (DAY, 2, {}),
                (DAY, 95, {"quote": "Измерено 20%."}),
                (DAY, 20, {"quote": "20%", "literal_span": [0, 1]}),
                (DAY, 20, {"line": 1}), (DAY, 20, {"line": 9}), (DAY, 20, {"line": True}),
                (DAY, 20, {"line": 4, "quote": "2025-01-03: 20%"}),
                (DAY, 20, {"quote": "Принято 20%"}), (DAY, 20, {"id": "0" * 64}), (DAY, 20, {"ref": "0" * 64}),
                (DAY, 20, {"path": "Sources/Originals/../Processed/bad.md"}), (DAY, 20, {"path": self.incoming}),
            ):
                with self.subTest(index=index, changes=changes, day=day, value=value), self.assertRaises(ValueError):
                    self.observe(kr, index, value, {**proof, **changes}, day, baseline=baseline)
                self.assertEqual(self.state(kr), before)
        for bad_val, bad_day, bad_extra in (
            ("true", DAY, {}), (1, DAY, {}), (False, "2026-01-02", {}), (False, DAY, {"literal_span": [0, 3]}),
        ):
            with self.assertRaises(ValueError):
                self.observe(kr, 2, bad_val, {**original, "line": 3}, bad_day, **bad_extra)
        self.assertEqual(self.state(kr), before)
        measured = self.observe(kr, 0, 20, proof)
        measured = self.observe(measured, 1, 20, proof)
        after = self.state(measured)
        path = self.root / original["path"]
        path.write_bytes(path.read_bytes() + b"\nChanged elsewhere")
        for index in (0, 1):
            with self.assertRaises(storage.ConflictError):
                self.observe(measured, index, 20, proof)
        reopened = self.service.show(kr["id"])
        for c in reopened["criteria"][:2]:
            self.assertTrue(c["measurement"]["source"]["unavailable"])
            self.assertIsNone(c["met"])
            self.assertIsNone(c["factualProgress"])
        issues = check_vault(self.root)["issues"]["items"]
        self.assertEqual(sum(r["code"] == "okr.source_unavailable" for r in issues), 2)
        self.assertEqual(self.state(measured), after)

    def test_history_correction_and_mcp_replay_use_the_same_primary_journal(self) -> None:
        kr = self.result()
        source = self.archive(f"{DAY}. Замер 40%.", f"{DAY}. Уточнено 45%.", "2026-01-02. Замер 30%.")
        first = self.service.measure(kr["id"], date=DAY, value=40, source={**source, "line": 1},
                                     revision=kr["revision"])
        corrected = self.observe(first, 0, 45, {**source, "line": 2})
        backfilled = self.observe(corrected, 0, 30, {**source, "line": 3}, "2026-01-02")
        after = self.state(backfilled)
        self.assertEqual(self.observe(first, 0, 45, {**source, "line": 2}), backfilled)
        self.assertEqual(self.state(kr), after)
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        params = dict(action="criterion_show", id=kr["id"], criterion_id=kr["criteria"][0]["id"],
                      history="measurements", limit=3)
        response = server.call_tool("okr_read", params)["structuredContent"]
        self.assertEqual([row["value"] for row in response["items"]], ["45", "40", "30"])
        self.assertEqual([row["source"]["line"] for row in response["items"]], [2, 1, 3])
        self.assertEqual(backfilled["measurement"], response["items"][0])
        self.assertEqual(check_vault(self.root)["status"], "ok")

    def test_mixed_line_accepts_only_disjoint_shared_excerpt(self) -> None:
        private = "Конфиденциально 35%."
        public = f"{DAY}. Замер 30%."
        original = self.archive(f"{public} {private}", actions=[
            {"kind": "context", "line": 1, "quote": private, "personal": True},
            {"kind": "context", "line": 1, "quote": public},
        ])
        kr = self.result()
        before = self.state(kr)
        with self.assertRaisesRegex(storage.ConflictError, "Личн"):
            self.service.add_criterion(
                kr["id"], title="База", kind="numeric", unit="%", operator=">=", target=60,
                revision=kr["revision"], request_id="baseline",
                baseline={"value": 35, "date": DAY, "source": {**original, "line": 1, "quote": "35%"}},
            )
        self.assertEqual(self.state(kr), before)
        for index in (0, 1):
            before = self.state(kr)
            for options in ({}, {"quote": "35%"}):
                with self.assertRaisesRegex(storage.ConflictError, "Личн"):
                    self.observe(kr, index, 35, {**original, "line": 1, **options})
            self.assertEqual(self.state(kr), before)
            kr = self.observe(kr, index, 30, {**original, "line": 1, "quote": public})
            self.assertNotIn(private, str(kr))
        self.assertEqual(check_vault(self.root)["status"], "ok")

    def test_copied_original_restricted_later_is_hidden_even_without_receipt(self) -> None:
        kr = self.result()
        sentence = f"{DAY}. УникальнаяФраза 35%."
        path = self.root / "Sources/Extracted/import/transcript.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sentence, encoding="utf-8")
        proof = {"path": path.relative_to(self.root).as_posix(), "line": 1}
        kr = self.observe(kr, 0, 35, proof)
        kr = self.observe(kr, 1, 35, proof)
        self.assertIn("/original/?path=", kr["measurement"]["source"]["href"])
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        self.assertIn(sentence, str(self.service.board(self.plan)))
        before = self.state(kr)
        (self.root / self.incoming).write_bytes(path.read_bytes())
        processed = Inbox(self.root).process({
            "path": self.incoming, "revision": Inbox(self.root).preview(self.incoming)["revision"],
            "person": {"name": "Учебный участник", "new": True},
            "facts": [{"kind": "observation", "visibility": "personal", "direction": self.area,
                       "line": 1, "text": sentence}],
        })
        for receipt in (True, False):
            if not receipt:
                (self.root / processed["processedPath"]).unlink()
            for index in (0, 1):
                with self.assertRaisesRegex(storage.ConflictError, "Личн"):
                    self.observe(kr, index, 35, proof)
            current = self.service.show(kr["id"])
            self.assertNotIn("УникальнаяФраза", str(current))
            self.assertTrue(current["measurement"]["source"]["unavailable"])
            for full in (True, False):
                frozen = self.service.board(self.plan, metric_history=full)
                self.assertNotIn("УникальнаяФраза", str(frozen))
                self.assertEqual(frozen["objectives"][0]["results"][0]["measurement"]["value"], "35")
            issues = check_vault(self.root)["issues"]["items"]
            self.assertEqual(sum(r["code"] == "okr.source_unavailable" for r in issues), 2)
            self.assertEqual(self.state(kr), before)

    def test_schedule_rechecks_original_access_including_retries(self) -> None:
        from second_brain.planning.api import Schedule
        from second_brain.reports.weekly_evidence import build_weekly_evidence

        task = Planning(self.root).create_task("Сверить акт")
        schedule = Schedule(self.root)
        text = f"{DAY}. Акт принят. ConfidentialExcerpt."
        path = self.root / "Sources/Extracted/import/transcript.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8-sig"))
        opts = dict(actor="ai", sources=[dict(path=path.relative_to(self.root).as_posix(), line=1)], reason=text)
        args = (task["id"], "completed", DAY)
        token = schedule.preview(*args, **opts)["revision"]
        saved = schedule.apply(*args, token, **opts)
        self.assertIn("ConfidentialExcerpt", str(saved["change"]))
        Planning(self.root).add_task(self.plan, task["id"])
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        self.assertEqual(build_weekly_evidence(self.root, self.plan, start=DAY, end=DAY)["eventCount"], 1)
        self.archive(text, actions=[dict(kind="context", line=1, quote=text, personal=True)])
        hidden = build_weekly_evidence(self.root, self.plan, start=DAY, end=DAY)
        self.assertEqual(hidden["eventCount"], 0)
        self.assertNotIn("ConfidentialExcerpt", str(hidden))
        with self.assertRaises(ValueError):
            schedule.preview(*args, **opts)
        replay = schedule.apply(*args, token, **opts)
        self.assertTrue(replay["replayed"])
        self.assertNotIn("ConfidentialExcerpt", str(replay))
        self.assertNotIn("ConfidentialExcerpt", str(schedule.history(task["id"])))

    def test_mcp_planned_dates_recheck_original_access_on_read_and_replay(self) -> None:
        task = Planning(self.root).create_task("Согласование замен", due="2027-02-03")
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        marker = "ConfidentialExcerpt"
        lines = ["Прогноз сдачи 2027-02-03.", f"Плановое начало 2027-01-21. {marker}.",
                 f"Плановое окончание 2027-02-02. {marker}."]
        path = self.root / "Sources/Extracted/import/transcript.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes("\r\n".join(lines).encode("utf-8-sig"))

        def call(tool: str, **args: Any) -> Row:
            response = server.call_tool(tool, dict(id=task["id"], **args))
            self.assertFalse(response["isError"], response)
            return response["structuredContent"]

        requests: dict[str, Row] = {}
        for number, (field, value) in enumerate(
            (("forecast", "2027-02-03"), ("start", "2027-01-21"), ("baseline", "2027-02-02")), 1
        ):
            ref = dict(path=path.relative_to(self.root).as_posix(), line=number)
            args: Row = dict(action="schedule", field=field, value=value, sources=[ref], reason=lines[number - 1])
            preview = call("task_manage", **args)
            requests[field] = dict(args, revision=preview["revision"])
            call("task_manage", **requests[field])
            event, = call("plan_read", action="task_history", field=field)["items"]
            self.assertEqual(event["sources"][0]["quote"], lines[number - 1])
            self.assertIn("href", event["sources"][0])

        before = call("plan_read", action="task_show")
        self.assertIn(marker, str(before["history"]))
        original = self.archive(*lines, actions=[
            dict(kind="context", line=i, quote=line, personal=i > 1) for i, line in enumerate(lines, 1)
        ])
        detail = call("plan_read", action="task_show")
        self.assertNotIn(marker, str(detail))
        self.assertEqual(detail["revision"], before["revision"])
        self.assertEqual((detail["due"], detail["forecast"], detail["completed"]), ("2027-02-03", "2027-02-03", None))
        self.assertEqual(detail["scheduleHistory"], before["scheduleHistory"])
        self.assertEqual(detail["scheduleHistory"][0]["sources"][0]["quote"], lines[0])
        journal = {entry["field"]: entry for entry in detail["history"]}
        for field in ("start", "baseline"):
            with self.subTest(field=field):
                request = requests[field]
                retry = {k: v for k, v in request.items() if k != "revision"}
                refused = server.call_tool("task_manage", dict(id=task["id"], **retry))
                self.assertTrue(refused["isError"])
                self.assertNotIn(marker, str(refused))
                replay = call("task_manage", **request)
                self.assertTrue(replay["replayed"])
                self.assertNotIn(marker, str(replay))
                self.assertEqual(replay["taskRevision"], before["revision"])
                event, = call("plan_read", action="task_history", field=field)["items"]
                self.assertEqual(event["domain"], "ganttHistory")
                self.assertEqual(detail[field], request["value"])
                for entry in (journal[field], event, replay["change"]):
                    self.assertEqual((entry["actor"], entry["revision"], entry["after"]),
                                     ("ai", request["revision"], request["value"]))
                    self.assertFalse(entry.get("reason"))
                    source, = entry["sources"]
                    self.assertEqual(source["id"], original["id"])
                    self.assertTrue(source["unavailable"])
                    self.assertNotIn("quote", source)
                    self.assertNotIn("href", source)

    def test_restricted_original_covers_live_and_frozen_tasks_resolutions_and_metrics(self) -> None:
        from second_brain.interfaces.web.intake_web import show_source_document
        from second_brain.interfaces.web.planning_web import plan_detail_read, plan_overview_read
        from second_brain.search.api import WorkspaceQuery
        from second_brain.okr.api import Progress
        from second_brain.planning.api import Gantt, GanttReport, Schedule, plan_readiness, redact_task
        from second_brain.reports.weekly_evidence import build_weekly_evidence
        from second_brain.projects.api import resolve_item

        kr = self.result("Личное")
        plans = Planning(self.root)
        task = plans.create_task("Приёмка", direction=self.area)
        active = plans.create_plan("Активный")["id"]
        for plan in (self.plan, active):
            plans.add_task(plan, task["id"])
        marker = "ConfidentialExcerpt"
        sentence = f"{DAY}. {marker} Замер 35%. Принято."
        path = self.root / "Sources/Extracted/import/transcript.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(sentence.encode("utf-8-sig"))
        ref = dict(path=path.relative_to(self.root).as_posix(), line=1)
        kr = self.observe(kr, 0, 35, ref)
        row = Progress(self.root).set_readiness(task["id"], value=35, kind="fact", actor="ai", date=DAY,
                                                 source=ref, reason=sentence, revision=task["revision"])
        row = Gantt(self.root).edit(dict(id=task["id"], field="latest", actor="ai", date=DAY,
                                         revision=row["revision"], sources=[ref], text=sentence))
        resolve_item(self.root, kind="task", item_id=task["id"], resolution="accepted_by_stakeholder",
                     date=DAY, reason=sentence, actor="manual", source=ref, revision=row["revision"])
        reports = GanttReport(self.root, legacy=True)
        draft = reports.view(self.plan, DAY)
        edited = reports.edit(self.plan, DAY, draft["revision"], [
            dict(resultId=kr["id"], month=DAY[:7], field="done", text=sentence, sources=[ref]),
        ], actor="ai")
        saved = reports.save(self.plan, DAY, edited["revision"])
        self.assertIn(marker, str(saved))
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        for plan in (self.plan, active):
            self.assertIn(marker, str(self.service.board(plan)["items"][0]["resolution"]))
        sealed = state_store.state_path(self.root, "plan", self.plan)
        before = sealed.read_bytes()
        task_path, raw, card, _ = plans.find("task", task["id"])
        card = {**card, "raw": raw.decode()}
        state = state_store.state_path(self.root, "task", task["id"])
        task_state = state.read_bytes()
        self.assertEqual(redact_task(self.root, card), card)

        def open_source(is_state: bool) -> tuple[int, str]:
            lines = (task_state if is_state else raw).decode().splitlines()
            n = next(n for n, line in enumerate(lines, 1)
                     if marker in line and (not is_state or line.strip().startswith('"reason":')))
            params = dict(kind=["task"], line=[str(n)], ref=[citations.line_ref(lines[n - 1])])
            if is_state:
                params["state"] = ["1"]
            code, document, _ = show_source_document(self.root, WorkspaceQuery(self.root), task["id"], params,
                                                       request_path="/source/" + task["id"], language="ru")
            return code, document.decode()

        for is_state in (True, False):
            status, html = open_source(is_state)
            self.assertEqual(status, 200)
            self.assertIn(marker, html)
        original = self.archive(sentence, actions=[dict(kind="context", line=1, quote=sentence, personal=True)])
        self.assertEqual(original["id"], kr["measurement"]["source"]["id"])
        masked = redact_task(self.root, card)
        self.assertTrue(masked["restricted"])
        for field in ("body", "raw"):
            self.assertNotIn(marker, masked[field])
            self.assertIn("[…]", masked[field])
            self.assertEqual(len(masked[field].splitlines()), len(card[field].splitlines()))
            self.assertIn("# Приёмка", masked[field])
        for is_state in (True, False):
            status, html = open_source(is_state)
            self.assertEqual(status, 409)
            self.assertNotIn(marker, html)
        self.assertEqual(task_path.read_bytes(), raw)
        self.assertEqual(state.read_bytes(), task_state)
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        for plan in (self.plan, active):
            board = self.service.board(plan)
            task_row = board["items"][0]
            self.assertEqual(task_row["readiness"]["value"], "35")
            self.assertEqual(task_row["resolution"]["actor"], "manual")
            for key in ("resolution", "readiness"):
                self.assertFalse(task_row[key]["reason"])
                source = task_row[key]["source"]
                self.assertTrue(source["unavailable"])
                self.assertEqual(set(source), {"path", "line", "id", "ref", "unavailable"})
            self.assertTrue(plan_readiness(self.root, plan)["items"][0]["source"]["unavailable"])
            for view in (board, plan_detail_read(self.root, "/api/plan", {"id": plan}),
                         plan_overview_read(self.root, "/api/plan/okr-board", {"id": plan},
                                            vault_binding="test", work_control=None)):
                self.assertNotIn(marker, str(view))
        for view in (reports.view(self.plan, snapshot_id=saved["snapshotId"]), reports.view(self.plan, DAY),
                     Schedule(self.root).history(task["id"]),
                     build_weekly_evidence(self.root, self.plan, start=DAY, end=DAY),
                     plan_detail_read(self.root, "/api/plan/task", {"id": task["id"]})):
            self.assertNotIn(marker, str(view))
        for compact in (True, False):
            for tool, params in (
                ("task_manage", dict(action="show", id=task["id"])),
                ("task_manage", dict(action="readiness", id=task["id"])),
                ("okr_read", dict(action="board", plan_id=active)),
                ("okr_read", dict(action="board", plan_id=self.plan)),
            ):
                answer = server.call_tool(tool, dict(params, compact=compact))
                self.assertFalse(answer["isError"], answer)
                self.assertNotIn(marker, str(answer))
        number = next(i for i, line in enumerate(card["raw"].splitlines(), 1) if marker in line)
        selected = server.call_tool("read_lines", dict(items=[dict(path=task["path"], start=number, end=number)]))
        self.assertFalse(selected["isError"], selected)
        self.assertNotIn(marker, str(selected))
        self.assertIn("[…]", selected["structuredContent"]["items"][0]["text"])
        search = server.call_tool("vault_search", dict(query=marker))
        self.assertFalse(search["isError"], search)
        self.assertEqual(search["structuredContent"]["items"], [])
        self.assertNotIn(marker, str(server.call_tool("record_get", dict(id=task["id"]))))
        self.assertEqual(before, sealed.read_bytes())

    def test_clipped_date_never_publishes_invalid_percent_or_count_and_legacy_rows_survive(self) -> None:
        from second_brain.okr.api import Progress

        self.result()
        task = Planning(self.root).create_task("Проверка", direction=self.area)
        identifier = task["id"]
        progress = Progress(self.root)
        source = self.archive("Код 12025-01-03: 20%.", "Код 12025-01-03: 1 из 5.", f"{DAY}. Выполнено 10%.")
        state = state_store.state_path(self.root, "task", identifier)
        for initial in (False, True):
            if initial:
                task = progress.set_readiness(identifier, value=10, actor="ai", date=DAY, kind="fact",
                                              source=dict(source, line=3), revision=task["revision"])
            before = state.read_bytes() if state.exists() else None
            for line, count, text in ((1, None, "20%"), (2, [1, 5], "1 из 5")):
                with self.assertRaisesRegex(ValueError, "Дата измерения расходится"):
                    progress.set_readiness(identifier, value=20, actor="ai", date=DAY, kind="fact", count=count,
                                           source=dict(source, line=line, quote=f"2025-01-03: {text}"),
                                           revision=task["revision"])
                fresh = Progress(self.root).readiness(identifier)
                self.assertEqual(fresh["revision"], task["revision"])
                self.assertEqual(fresh["total"], int(initial))
                self.assertEqual(state.read_bytes() if state.exists() else None, before)
        # Reproduce an already persisted bad excerpt, keeping the prior valid reading intact.
        _, rows = state_store.get_domain(self.root, "task", identifier, "readiness")
        rows.append(dict(rows[0], value="20", source=dict(rows[0]["source"], line=1, quote="2025-01-03: 20%")))
        state_store.write_domain(self.root, "task", identifier, "readiness", rows)
        damaged = state.read_bytes()
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        detail = server.call_tool("task_manage", dict(action="readiness", id=identifier))["structuredContent"]
        self.assertEqual(detail["diagnostic"]["invalidRows"], [2])
        self.assertEqual(detail["diagnostic"]["storedRows"], 2)
        self.assertTrue(detail["diagnostic"]["readOnly"])
        self.assertIsNone(detail["readiness"])
        self.assertNotIn("2025-01-03", str(detail))
        with self.assertRaises(storage.ConflictError):
            progress.set_readiness(identifier, value=40, actor="manual", reason="Сверено", date=DAY,
                                   kind="estimate", revision=detail["revision"])
        self.assertEqual(damaged, state.read_bytes())

    def test_equal_immutable_lines_on_different_samples_are_distinct_with_retry_and_correction(self) -> None:
        kr = self.result("Парфюмерия")
        text = f"{DAY}. Замер 35%."
        source = self.archive("Образец 1", text, "Образец 2", text)
        for index in (0, 1):
            first = self.observe(kr, index, 35, dict(source, line=2))
            with self.assertRaises(storage.ConflictError):
                self.observe(kr, index, 35, dict(source, line=4))
            second = self.observe(first, index, 35, dict(source, line=4))
            self.assertNotEqual(first["revision"], second["revision"])
            self.assertEqual(self.observe(first, index, 35, dict(source, line=4)), second)
            self.assertEqual(self.observe(kr, index, 35, dict(source, line=2)), second)
            fresh = KeyResults(self.root).show(kr["id"])
            self.assertEqual([row["source"]["line"] for row in fresh["criteria"][index]["history"]], [2, 4])
            kr = second

    def test_source_cache_is_request_local_and_off_page_corruption_still_blocks_reads(self) -> None:
        from unittest.mock import patch
        from second_brain.core import evidence, originals
        from second_brain.okr import okr_criteria_events
        from second_brain.okr.api import Progress

        kr = self.result()
        task = Planning(self.root).create_task("Сверка", direction=self.area)
        progress = Progress(self.root)
        sources = [self.archive(*(f"{DAY}. Замер {n}%." for n in group))
                   for group in (range(1, 6), range(6, 11))]
        for n in range(1, 11):
            ref = dict(sources[(n - 1) // 5], line=(n - 1) % 5 + 1)
            with patch.object(okr_criteria_events, "replay_event", wraps=okr_criteria_events.replay_event) as replay:
                kr = self.observe(kr, 1, n, ref)
                self.assertLessEqual(replay.call_count, n + 3)
            task = progress.set_readiness(task["id"], value=n, kind="fact", actor="ai", date=DAY,
                                          source=ref, revision=task["revision"])
        with patch.object(originals, "original_text", wraps=originals.original_text) as read:
            whole = progress.readiness(task["id"])
            self.assertEqual(read.call_count, 2)
            self.assertEqual([x["value"] for x in whole["items"]], list(map(str, range(10, 0, -1))))
        cid = kr["criteria"][1]["id"]
        with patch.object(evidence, "verify_source_line", wraps=evidence.verify_source_line) as verify:
            page = self.service.criterion_page(kr["id"], cid, history="measurements", limit=1)
            self.assertEqual(page["total"], 10)
            self.assertEqual(page["items"], [kr["criteria"][1]["measurement"]])
            self.assertEqual(verify.call_count, 1)
        (self.root / sources[0]["path"]).unlink()
        changed = progress.readiness(task["id"])
        self.assertEqual(whole["items"][:5], changed["items"][:5])
        self.assertTrue(all(x["source"]["unavailable"] and "quote" not in x["source"]
                            for x in changed["items"][5:]))
        _, events = state_store.get_domain(self.root, "key_result", kr["id"], "criteriaEvents")
        events[3]["value"] = "99"
        state_store.write_domain(self.root, "key_result", kr["id"], "criteriaEvents", events)
        with self.assertRaises(storage.ConflictError):
            self.service.criterion_page(kr["id"], cid, history="measurements", limit=1)
