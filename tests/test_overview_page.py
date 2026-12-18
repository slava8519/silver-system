import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode

from second_brain.core import storage
from second_brain.gateway import api as gateway
from second_brain.gateway import catalog
from second_brain.vault import api as history_archive
from second_brain.planning.api import Gantt, Planning
from second_brain.projects import api as project_updates
from second_brain.interfaces.web.webserver import server
from second_brain.interfaces.web.work_control import owner_url


class OverviewPageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = storage.initialize(Path(temporary.name) / "Учебный обзор")
        self.http = server(self.root, 0, mode="work")
        worker = threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.http.shutdown)

    def get(self, endpoint, *, expected=200, **params):
        connection = HTTPConnection("127.0.0.1", self.http.server_port, timeout=5)
        try:
            connection.request("GET", endpoint + ("?" + urlencode(params) if params else ""))
            response = connection.getresponse()
            self.assertEqual(response.status, expected, endpoint)
            return json.load(response) if response.headers.get_content_type() == "application/json" else response.read().decode()
        finally:
            connection.close()

    def cli(self, *args):
        result = subprocess.check_output(
            [sys.executable, "-m", "second_brain", "--vault", str(self.root), "overview", *args],
            cwd=Path(__file__).resolve().parents[1], text=True, timeout=10)
        return json.loads(result)

    def test_catalog_context_and_report_drafts_in_chromium(self):
        with TemporaryDirectory() as profile:
            self.browser_html("records", profile, "catalog-and-report-drafts.mjs")

    def test_report_draft_lifecycle_in_chromium(self):
        with TemporaryDirectory() as profile:
            self.browser_html("reports", profile, "report-draft-lifecycle.mjs")

    def test_new_report_restores_unattached_source_in_chromium(self):
        with TemporaryDirectory() as profile:
            self.browser_html("reports/new", profile, "report-source-draft.mjs")

    def test_personalization_review_in_chromium(self) -> None:
        for name in ("Work", "Home", "Perfumery"):
            direction = storage.read_record(storage.create(self.root, "direction", name))["id"]
            storage.create(self.root, "project", name + " project", direction=direction)
        with TemporaryDirectory() as profile:
            self.browser_html("personalization", profile, "personalization.mjs")
        self.assertFalse(self.get("/api/inbox")["items"])

    def test_gateway_source_controls_in_chromium(self) -> None:
        env = storage.read_record(storage.create(
            self.root, "note", "Сборка", "## Источники\n- mcp: logs\n- mcp: not-in-profile", aliases=["environment/v1"],
        ))
        home = self.root.parent / "private-gateway"
        revision = "a" * 64
        limits = {"cost": 2, "maxWindow": 600, "maxRows": 30, "timeout": 12}
        gateway.publish(home, self.root, {
            "profile": "training", "revision": revision,
            "groups": [{"id": "test", "concurrency": 2, "perMinute": 20, "unitsPerMinute": 40}],
            "sources": [{"id": name, "group": "test", "tools": [{"name": "read", **limits}]} for name in ("logs", "code")],
        })
        gateway.reject(home, revision, "logs", "read", "window")
        with patch.dict(os.environ, SECOND_BRAIN_GATEWAY_HOME=str(home)), TemporaryDirectory() as profile:
            before = self.get("/api/gateway")
            self.browser_html("gateway?environment=" + env["id"], profile, "gateway.mjs")
            after = self.get("/api/gateway")
        self.assertNotEqual(before["revision"], after["revision"])
        self.assertFalse(any(source["paused"] for source in after["sources"]))
        self.assertEqual(before["events"], after["events"])

    def test_gateway_local_approval_and_reconciliation_in_chromium(self) -> None:
        home = self.root.parent / "gateway-home"
        revision = "a" * 64
        gateway.publish(home, self.root, {
            "version": 2, "profile": "local", "revision": revision, "groups": [], "sources": [],
            "local": {"tools": sorted(catalog.LOCAL_TOOLS), "modes": ["daily", "investigation"]},
        })
        session = gateway.local_open(home, revision, "daily")
        for tool, effect, outcome in (("record_get", "read", "ok"), ("record_write", "write", "unknown")):
            gateway.local_check(home, session, tool, effect)
            operation = gateway.local_send(home, session, tool, effect)
            gateway.local_finish(home, operation, outcome)
        args = '["task_manage",{"action":"close_with_cascade","id":"sample","revision":"123"}]'
        digest = hashlib.sha256(args.encode()).hexdigest()
        gateway.local_check(home, session, "task_manage", "write")
        with self.assertRaisesRegex(ValueError, "confirmation_required"):
            gateway.local_send(home, session, "task_manage", "write", confirmation=digest)
        (self.root / ".mcp.json").write_text('{"mcpServers":{"second-brain":{"command":"second-brain-mcp"}}}')
        with patch.dict(os.environ, SECOND_BRAIN_GATEWAY_HOME=str(home)), TemporaryDirectory() as profile:
            self.browser_html("gateway", profile, "gateway-local.mjs")
            state = self.get("/api/gateway")["local"]
        self.assertFalse(state["unknown"])
        self.assertFalse(state["paused"])
        self.assertFalse(state["pending"])
        gateway.local_close(home, session)

    def test_environment_and_analysis_round_trip_in_chromium(self) -> None:
        for area in ("Управление ИТ-проектами", "Личное", "Парфюмерия"):
            direction = storage.read_record(storage.create(self.root, "direction", area))["id"]
            storage.create(self.root, "note", "Основание " + area, "Проверяемая запись.", direction=direction)
        project = storage.read_record(storage.create(self.root, "project", "Проверка"))["id"]
        with TemporaryDirectory() as profile:
            ids = json.loads(self.browser_html("new/environment?project=" + project, profile, "environment-cards.mjs"))
        self.assertEqual(len(set(ids)), 3)
        rows = self.get("/api/record", id=project, view="current")["environments"]
        self.assertEqual({row["id"] for row in rows}, set(ids))
        for record_id in ids:
            card = self.get("/api/record", id=record_id)
            self.assertEqual(card["type"], "note")
            self.assertIn("environment/v1", card["aliases"])
            self.assertEqual(len(card["environment"]["analyses"]), 1)
            self.assertIn("[Основание ", card["environment"]["sections"]["sources"])
            self.assertIn("Дополнение", card["body"])
        self.assertEqual(self.get("/api/check")["issues"]["total"], 0)

    def test_empty_states_leave_existing_overview_and_navigation_available(self):
        states = self.get("/api/direction-states")
        self.assertEqual((states["items"], states["total"], states["truncated"]), ([], 0, False))
        self.assertEqual(self.cli("--states"), states)
        self.assertEqual(self.get("/api/workspace")["records"], [])
        self.assertEqual(self.cli("--brief")["counts"]["direction"], 0)
        self.assertTrue(self.cli("--folders")["items"])
        shell = self.get("/")
        self.assertNotIn('data-page="plans"', shell)
        self.assertNotIn('data-page="gateway"', shell)
        for route in ("overview", "inbox", "activity", "records", "environments", "people", "map"):
            with self.subTest(route=route):
                self.assertIn(f'href="#{route}"', shell)
        self.assertIn('href="/about.html"', shell)

    def browser_html(self, route, profile, script="document.mjs"):
        chrome = (shutil.which("chromium") or shutil.which("google-chrome")
                  or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        if not Path(chrome).is_file():
            self.skipTest("Для проверки навигации нужен Chromium.")
        chrome_args = [chrome, "--headless", "--disable-gpu", "--no-first-run", "--no-sandbox", "--disable-extensions",
                       "--user-data-dir=" + profile]
        url = f"http://127.0.0.1:{self.http.server_port}/#{route}"
        if script in {"gateway-local.mjs", "gateway.mjs", "personalization.mjs"}:
            url = owner_url(self.http.server_port, self.http.owner.key, fragment="#" + route)
        node = shutil.which("node")
        if node:
            port_file = Path(profile) / "DevToolsActivePort"
            port_file.unlink(missing_ok=True)
            with subprocess.Popen([*chrome_args, "--remote-debugging-port=0", "about:blank"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as browser:
                try:
                    helper = Path(__file__).parent / "browser" / script
                    result = subprocess.run([node, str(helper), str(port_file), url],
                                            capture_output=True, text=True, timeout=30)
                    if result.returncode != 77:  # Older Node versions lack a built-in WebSocket.
                        self.assertEqual(result.returncode, 0, result.stderr)
                        return result.stdout
                finally:
                    try:
                        browser.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        browser.terminate()
                        try:
                            browser.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            browser.kill()
        if script != "document.mjs":
            self.skipTest("Для переходов в браузере нужен Node.js со встроенным WebSocket.")
        # Keep the Chromium-only path for installations without a supported Node.
        for _ in range(3):
            html = subprocess.check_output([
                *chrome_args, "--virtual-time-budget=5000", "--dump-dom", url],
                text=True, timeout=20, stderr=subprocess.DEVNULL)
            if '<main id="content" tabindex="-1" aria-busy="true"' not in html:
                return html
        self.fail(f"Страница #{route} не дождалась ответа API.")

    def test_project_and_kr_conflict_survives_reload_in_chromium(self):
        from second_brain.okr.api import KeyResults

        direction = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        projects = [storage.read_record(storage.create(self.root, "project", name, direction=direction))["id"]
                    for name in ("Маяк", "Кедр")]
        results = KeyResults(self.root)
        plan = results.planning.create_plan("План квартала")
        objective = results.create_objective("Цель квартала", plan_id=plan["id"], direction=direction)
        kr = results.create("Отклик сервиса", objective_id=objective["id"], target=25, unit="мс")
        with TemporaryDirectory() as profile:
            self.browser_html("offplan-gantt", profile, "offplan-membership.mjs")
        self.assertCountEqual([row["id"] for row in results.show(kr["id"])["contextProjects"]], projects)
        activity = self.get("/api/plan/activity")
        included = [p["id"] for p in activity["projects"] if any(link["explicitlyIncluded"] for link in p["plans"])]
        self.assertEqual(included, projects[:1])

    def test_original_viewer_distinguishes_literal_percent_escapes_in_filenames(self) -> None:
        parent = self.root / "Sources" / "Extracted"
        parent.mkdir(parents=True, exist_ok=True)
        (parent / "Shop%20A.txt").write_text("Header\nLiteral percent\n", encoding="utf-8")
        (parent / "Shop A.txt").write_text("Header\nSpace only\n", encoding="utf-8")
        doc = self.get("/original/", path="Sources/Extracted/Shop%20A.txt", start=2)
        self.assertIn("Literal percent", doc)
        self.assertNotIn("Space only", doc)
        self.get("/original/", path="Sources/Extracted/../Private.txt", expected=400)

    def test_environment_search_selection_mobile_and_nested_original_in_chromium(self) -> None:
        source = self.root / "Sources" / "Originals" / "Import" / "Shop + 2.md"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("Предисловие\nПробаМакетАнализ\n", encoding="utf-8")
        for area, name in (("Личное", "Поездка"), ("Парфюмерия", "Наблюдения за пробами")):
            direction = storage.read_record(storage.create(self.root, "direction", area))
            storage.create(self.root, "note", name, "## Назначение\nСопоставить результаты.\n",
                           aliases=["Сверка", "environment/v1"], direction=direction["id"])
        proof = storage.read_record(storage.create(self.root, "note", "Правило", "Учебный магазин.\n"))
        target = f"Правило.md#L{proof['body_start']}@"
        body = ("## Границы\nУчебный магазин.\n\n## Источники\n"
                f"[Актуальное правило]({target}{proof['revision']})\n\n[Старая ссылка]({target}{'0' * 64})\n")
        storage.create(self.root, "note", "Учебный магазин", body, aliases=["environment/v1"])
        for n in range(24):
            storage.create(self.root, "note", "Проверка " + str(n) + " " + "LongTitle" * 7,
                           aliases=["environment/v1"])
        with TemporaryDirectory() as profile:
            self.browser_html("records", profile, "environment-navigation.mjs")

    def test_back_from_source_and_gantt_restores_filtered_list(self):
        body = "\n".join(f"Проверка {i}" for i in range(150))
        project = storage.read_record(storage.create(self.root, "project", "Маяк", body))
        planning = Planning(self.root)
        task = planning.create_task("Собрать стенд", project=project["id"])
        for title in ("Загрузить данные", "Проверить сценарий"):
            planning.create_task(title, project=project["id"])
        chart = Gantt(self.root)
        task = chart.edit({"id": task["id"], "revision": task["revision"], "actor": "manual",
                           "field": "brief", "text": "Стенд готов. • Сделано — проверили доступ; загрузили данные • Дальше — запустить тест"})
        chart.edit({"id": task["id"], "revision": task["revision"], "actor": "manual",
                    "field": "latest", "date": "2026-12-14", "text": "14.12.26. Стенд готов. • Решение — начать проверку"})
        storage.create(self.root, "project", "Кедр")
        with TemporaryDirectory() as profile:
            self.browser_html("record/" + project["id"] + "?line=110", profile, "workspace-back.mjs")

    def test_inbox_and_directory_restore_drafts_filters_and_parent_routes(self):
        from second_brain.inbox.api import Capture, Inbox
        from second_brain.people.api import Teams
        people = Teams(self.root)
        for number in range(1, 26):
            person = people.create_person(f"Тестовый участник {number:02}", request_id=f"directory-back-{number}")
            if number == 24:
                area = storage.read_record(storage.create(self.root, "direction", "Издательство"))
                role = "Готовит обложки."
                item = Capture(self.root).save_text(role, "Редколлегия")
                Inbox(self.root).process({"path": item["path"], "revision": item["revision"], "person": {"id": person["id"]},
                    "facts": [{"kind": "role", "direction": area["id"], "visibility": "shared", "line": 1, "text": role}]})
        with TemporaryDirectory() as profile:
            self.browser_html("inbox", profile, "inbox-people-back.mjs")

    def test_gantt_months_edit_present_and_reopen_snapshot(self):
        from second_brain.okr.api import KeyResults
        from second_brain.planning.api import GanttReport
        keys = KeyResults(self.root)
        direction = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]
        work = Planning(self.root)
        plan = work.create_plan("Коллекция")["id"]
        goal = keys.create_objective("Зимняя серия", plan_id=plan, direction=direction)
        task = work.create_task_in_plan(plan, "Проверить образцы", direction=direction, due="2026-12-24")
        keys.create("Отобрать образцы", objective_id=goal["id"], target="3", unit="шт.", task_ids=[task["id"]])
        other = keys.create_objective("Летняя серия", plan_id=plan, direction=direction)
        keys.create("Выбрать флаконы", objective_id=other["id"], target="2", unit="шт.")
        with TemporaryDirectory() as profile:
            self.browser_html("plan/" + plan + "?tab=report&asOf=2026-11-18", profile, "gantt-months.mjs")
        draft = GanttReport(self.root).view(plan, "2026-11-18")
        self.assertEqual(len(draft["snapshots"]), 1)
        self.assertTrue(draft["objectives"][0]["results"][0]["cells"][1]["done"]["manual"])

    def test_gantt_result_types_edit_and_transfer_across_views(self) -> None:
        from datetime import date
        from second_brain.okr.api import KeyResults, Progress
        today = date.today()
        keys, work = KeyResults(self.root), Planning(self.root)
        plan = work.create_plan(f"OKR Q{(today.month - 1) // 3 + 1} {today.year}")["id"]
        area = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        goal = keys.create_objective("Цель 1 · Восстановление", plan_id=plan, direction=area)
        task = work.create_task_in_plan(plan, "Контрольная проверка", direction=area, due=today.isoformat())
        kr = keys.create("КР 1.1 · Отчёт", objective_id=goal["id"], target="3", unit="шт.", task_ids=[task["id"]])
        progress = Progress(self.root)
        edge = progress.set_weight(kr["id"], task_id=task["id"], weight=1, revision=kr["revision"])
        progress.set_weight(kr["id"], weight=1, revision=edge["revision"])
        progress.set_readiness(task["id"], kind="estimate", value=65, date=today.isoformat(), actor="manual",
                               reason="Проверена часть", revision=work.task(task["id"])["revision"])
        with TemporaryDirectory() as profile:
            self.browser_html("plan/" + plan + "?tab=report&asOf=" + today.isoformat(), profile, "gantt-outcomes.mjs")
        objective = Gantt(self.root).view(plan)["objectives"][0]
        self.assertEqual(objective["outcome"]["dueQuarter"], f"{today.year + 1}-Q1")
        result = objective["results"][0]["outcome"]
        self.assertEqual(result["mode"], "metric")
        self.assertEqual(result["previousDue"], today.isoformat())
        self.assertEqual(result["dueQuarter"], f"{today.year + 1}-Q1")
        self.assertEqual(len(result["history"]), 2)

    def test_active_plan_edits_in_chromium(self) -> None:
        if __package__:
            from .plan_edits_fixture import check_plan_edits
        else:
            from plan_edits_fixture import check_plan_edits
        check_plan_edits(self)

    def test_create_rename_and_reopen_inline_okr_initiatives(self):
        from second_brain.okr.api import KeyResults
        keys = KeyResults(self.root)
        direction = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]
        plan = Planning(self.root).create_plan("Декабрь")
        goal = keys.create_objective("Подготовить поездку", plan_id=plan["id"], direction=direction)
        result = keys.create("Собрать вещи", objective_id=goal["id"])
        with TemporaryDirectory() as profile:
            self.browser_html("okr?plan=" + plan["id"], profile, "okr-initiatives.mjs")
        initiative, = keys.show(result["id"])["tasks"]
        self.assertEqual(initiative["title"], "Собрать аптечку")

    def test_okr_quarter_chart_layout_in_chromium(self) -> None:
        from second_brain.okr.api import KeyResults
        from second_brain.planning.api import set_metric
        keys, work = KeyResults(self.root), Planning(self.root)
        plan = work.create_plan("OKR Q4 2026")["id"]
        for title in ("ИТ", "Личное", "Парфюмерия"):
            area = storage.read_record(storage.create(self.root, "direction", title))["id"]
            goal = keys.create_objective("Цель 1 · Проверить готовность", plan_id=plan, direction=area)
            task = work.create_task_in_plan(plan, "1.1.2 · Испытания", direction=area)
            result = keys.create("КР 1.1 · Итог испытаний", objective_id=goal["id"], target="10", unit="шт.",
                                 task_ids=[task["id"]])
            metric, = [m for m in Gantt(self.root).view(plan)["metrics"] if m["resultId"] == result["id"]]
            points = []
            for month, target in zip((10, 11, 12), ("3", "7", None)):
                mark = work.create_task_in_plan(plan, f"Итог месяца {month}", direction=area, kind="milestone",
                                                due=f"2026-{month}-20")
                points.append({"taskId": mark["id"], "target": target})
            set_metric(self.root, plan, result["id"], metric["id"], owner="result", points=points,
                       short_label="Испытания", revision=Gantt(self.root).view(plan)["revision"])
        with TemporaryDirectory() as profile:
            self.browser_html(f"plan/{plan}?okr={goal['id']}&task={task['id']}", profile, "gantt-okr-layout.mjs")

    def test_gantt_initiative_members_in_chromium(self) -> None:
        from second_brain.okr.api import KeyResults
        from second_brain.planning.api import Schedule
        keys, planning = KeyResults(self.root), Planning(self.root)
        area = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        plan = planning.create_plan("План проверки")
        goal = keys.create_objective("Проверить сервисы", plan_id=plan["id"], direction=area)
        name = "1.1.2 · Проверка стенда под высокой нагрузкой"
        row = planning.create_task(name, direction=area)
        kr = keys.create("Провести прогон", objective_id=goal["id"], task_ids=[row["id"]])
        keys.create("Проверить выгрузку", objective_id=goal["id"])
        journal = Gantt(self.root)
        first = "1.1.2.д1 · Подготовить стенд для проверки"
        second = "1.1.2.х2 · Загрузка записей тестовых магазинов"
        child = planning.create_task_in_plan(plan["id"], first, parent_id=row["id"],
                                             expected_revision=plan["revision"])
        sibling = planning.create_task_in_plan(plan["id"], second, parent_id=row["id"],
                                               expected_revision=planning.view(plan["id"])["revision"])
        journal.edit({"id": child["id"], "revision": child["revision"], "actor": "manual",
                      "field": "latest", "text": "Стенд готов", "date": "2026-12-01"})
        schedule = Schedule(self.root)
        for task, date in ((child, "2020-10-14"), (sibling, "2020-10-29"), (row, "2020-11-13")):
            options = {"actor": "manual", "reason": "Проверка завершена"}
            preview = schedule.preview(task["id"], "completed", date, **options)
            schedule.apply(task["id"], "completed", date, preview["revision"], **options)
        manual = journal.edit({"id": row["id"], "revision": journal.detail(row["id"])["revision"], "actor": "manual",
                               "field": "brief", "text": "Ручной итог"})
        another = planning.create_task("Уточнить протокол")
        planning.add_task(plan["id"], another["id"])
        with TemporaryDirectory() as profile:
            self.browser_html("plan/" + plan["id"] + "?task=" + child["id"], profile, "gantt-members.mjs")
        self.assertEqual(journal.detail(row["id"])["revision"], manual["revision"])
        self.assertEqual({task["title"] for task in keys.show(kr["id"])["tasks"]},
                         {name, "Проверка базы", "Проверка кеша"})
        members = [r for r in planning.view(plan["id"])["items"] if r.get("parentId") == row["id"]]
        self.assertEqual({r["title"] for r in members}, {first, second, "Собрать результаты", "Уточнить протокол"})

    def test_okr_board_records_a_sourced_zero_after_baseline(self):
        from second_brain.okr.api import KeyResults
        keys = KeyResults(self.root)
        direction = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]
        plan = Planning(self.root).create_plan("Зимняя серия")
        goal = keys.create_objective("Проверить образцы", plan_id=plan["id"], direction=direction)
        result = keys.create("Подтвердить стойкость", unit="ч", objective_id=goal["id"])
        note = storage.create(self.root, "note", "Журнал проб", "2026-11-20. Стойкость 3 ч.\n2026-11-23. Стойкость 0 ч.")
        source = {"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]}
        result = keys.add_criterion(result["id"], title="Стойкость", kind="numeric", primary=True,
                                    operator=">=", target=4, request_id="duration", revision=result["revision"],
                                    baseline={"value": 3, "date": "2026-11-20", "source": source})
        result = keys.add_criterion(result["id"], title="Аромат сохранён", kind="boolean",
                                    request_id="scent", revision=result["revision"])
        project = storage.read_record(storage.create(self.root, "project", "Зимние пробы", direction=direction))
        keys.context_project(result["id"], project["id"], present=True, revision=result["revision"])
        with TemporaryDirectory() as profile:
            self.browser_html("okr?plan=" + plan["id"], profile, "okr-checks.mjs")
        numeric, qualitative = keys.show(result["id"])["criteria"]
        self.assertEqual((numeric["measurement"]["value"], numeric["met"]), ("0", False))
        self.assertEqual(numeric["measurement"]["source"]["line"], source["line"] + 1)
        self.assertEqual(numeric["measurement"]["source"]["quote"], "Стойкость 0 ч.")
        self.assertIsNone(qualitative["measurement"])

    def test_one_planning_tab_for_bookmarks_filtered_catalog_and_chart(self):
        plan = Planning(self.root).create_plan("Зимние пробы")
        with TemporaryDirectory() as profile:
            for route in ("plans?q=пробы", "activity?view=plans", "plan/" + plan["id"]):
                with self.subTest(route=route):
                    html = self.browser_html(route, profile)
                    self.assertIn('data-page="activity" aria-current="page">Проекты и Гант', html)
                    self.assertNotIn('data-page="plans"', html)
                    self.assertIn("Зимние пробы", html)
                    if not route.startswith("plan/"):
                        self.assertIn('aria-pressed="true">Планы</button>', html)

    def test_browser_opens_new_and_edit_forms_with_an_unrelated_broken_note(self):
        healthy = storage.read_record(storage.create(self.root, "project", "Здоровая карточка"))
        (self.root / "Notes/Правка.md").write_text("---\nid: unfinished\ntype: note\ntitle: В работе\n", encoding="utf-8")
        self.get("/api/workspace", expected=400)
        with TemporaryDirectory() as profile:
            for route, title in (("new/note", "Новая карточка"), ("edit/" + healthy["id"], "Редактировать карточку")):
                with self.subTest(route=route):
                    html = self.browser_html(route, profile)
                    if route.startswith("edit/"):
                        self.assertIn(f'id="editor-dialog-title" tabindex="-1">{title}</h2>', html)
                        self.assertIn('class="editor-dialog" aria-labelledby="editor-dialog-title" open', html)
                    else:
                        self.assertIn(f'class="work-title">{title}</h1>', html)
                    self.assertIn('class="work-panel work-editor"', html)

    def test_record_links_open_managed_and_plain_markdown_inside_the_card_folders(self):
        card = storage.create(self.root, "project", "Зелёный чай", "## Образцы\n\nТри пробы.")
        path = card.relative_to(self.root).as_posix()
        by_path = self.get("/api/record", path=path)
        self.assertEqual(by_path, self.get("/api/record", id=by_path["id"]))
        folder = self.root / "Notes" / "Sampling"
        folder.mkdir()
        note = folder / "Дегустация.md"
        raw = "---\norigin: demo\n---\n# Дегустация\n\n## Вывод\n\nОбразец принят."
        note.write_text(raw, encoding="utf-8")
        result = self.get("/api/record", path="Directions/Дегустация.md", short="1")
        self.assertEqual((result["type"], result["path"], result["raw"], result["body"]),
                         ("markdown", "Notes/Sampling/Дегустация.md", raw, raw[raw.index("#"):]))
        self.assertEqual(self.get("/api/record", path="Дегустация.md", short="1"), result)
        # Two short names must never silently take the reader to the wrong source.
        (self.root / "Projects" / note.name).write_text("Другие пробы.", encoding="utf-8")
        self.get("/api/record", path="Directions/Дегустация.md", short="1", expected=400)
        self.assertEqual(self.get("/api/record", path=result["path"], short="1")["raw"], raw)
        (self.root / "Notes" / "Outside.md").symlink_to(self.root / "Home.md")
        for invalid in ("Settings/Test.md", "Notes/../../Home.md", "/Notes/Test.md", "Notes/.cache/File.md",
                        "Notes/Outside.md", "Notes/Test.exe", "Notes/..\\Home.md", "People/Test.md"):
            with self.subTest(invalid=invalid):
                self.get("/api/record", path=invalid, expected=400)
        for missing, short in (("Нет такой заметки.md", "1"), ("Notes/Sampling/Нет такой заметки.md", "0")):
            with self.subTest(missing=missing):
                error = self.get("/api/record", path=missing, short=short, expected=404)["error"]
                self.assertIn(f"Документ «{missing}» не найден", error)
                self.assertNotIn("хранилище", error.lower())
        self.assertEqual(self.get("/api/record", path=path), by_path)

    def test_missing_vault_is_identified_when_following_a_document_link(self):
        self.root.rename(self.root.with_name("Перемещённое хранилище"))
        for name, short in (("Первая запись.md", "1"), ("Notes/Первая запись.md", "0")):
            with self.subTest(name=name):
                error = self.get("/api/record", path=name, short=short, expected=404)["error"]
                self.assertIn("Хранилище недоступно", error)
                self.assertNotIn(name, error)

    def test_current_project_by_id_path_and_short_name_omits_the_full_markdown(self):
        old = "Снимок до переключения."
        body = "## История статусов\n\n" + (old + "\n") * 400
        path = storage.create(self.root, "project", "Окно поставки", body, status="Согласовано")
        record = storage.read_record(path)
        revision = record["revision"]
        for field, text in [("brief", "Поставка согласована.")] + [("event", f"Решение {n}.") for n in range(4)]:
            saved = project_updates.write_update(self.root, record["id"], field=field, text=text,
                                                 actor="manual", revision=revision)
            revision = saved["revision"]
        relative = path.relative_to(self.root).as_posix()
        for selector in ({"id": record["id"]}, {"path": relative}, {"path": path.name, "short": 1}):
            with self.subTest(selector=selector):
                current = self.get("/api/record", **selector, view="current")
                self.assertTrue({"raw", "body", "displayBody", "body_start"}.isdisjoint(current))
                self.assertEqual((current["status"], current["revision"]), ("Согласовано", revision))
                self.assertEqual(current["fieldSources"]["status"]["path"], relative)
                updates = current["projectUpdates"]
                self.assertEqual((updates["brief"]["text"], updates["total"]), ("Поставка согласована.", 4))
                self.assertEqual([e["text"] for e in updates["events"]], ["Решение 3.", "Решение 2.", "Решение 1."])
                self.assertNotIn(old, json.dumps(current, ensure_ascii=False))
                full = self.get("/api/record", **selector)
                self.assertEqual(full["raw"], path.read_text())
                self.assertIn(old, full["body"])
                self.assertIn("Решение 0.", full["body"])

        with TemporaryDirectory() as profile:
            route = "record/" + record["id"]
            compact = self.browser_html(route, profile)
            self.assertIn("Полный текст и история", compact)
            self.assertNotIn(old, compact)
            self.assertNotIn("Решение 0.", compact)
            full = self.browser_html(route + "?view=full", profile)
            self.assertIn("К сводке проекта", full)
            self.assertIn(old, full)
            self.assertIn("Решение 0.", full)
            line = next(n for n, text in enumerate(path.read_text().splitlines(), 1) if text == old)
            self.assertIn('class="source-line highlight"', self.browser_html(route + "?line=" + str(line), profile))

    def test_verified_quarter_opens_as_read_only_markdown_in_the_workspace(self):
        body = "## Журнал\n" + "".join(f"- 2020-01-{n:02d} — Зимняя проба {n}.\n" for n in range(1, 7))
        project = storage.create(self.root, "project", "Парфюмерная коллекция", body)
        original = storage.read_record(project)
        key = original["id"]
        sentence = "- 2020-01-01 — Зимняя проба 1."
        initial = project.read_text().splitlines()
        old = {"line": initial.index(sentence) + 1, "revision": original["revision"]}
        plan = history_archive.rotate(self.root, key, as_of="2025-01-01")
        self.assertEqual(plan["moved"], 1)
        history_archive.rotate(self.root, key, as_of="2025-01-01", apply=plan["revision"])
        archive, = plan["archives"]
        current = self.get("/api/record", id=key, view="current")
        self.assertEqual(current["projectUpdates"]["archives"], [{"path": archive["path"], "quarter": "2020-Q1"}])
        self.assertIsNone(current["projectUpdates"]["brief"])
        read = self.get("/api/record", path=archive["path"])
        self.assertEqual((read["project_id"], read["type"], read["raw"]),
                         (key, "markdown", (self.root / archive["path"]).read_text()))
        self.assertIn("Зимняя проба 1.", read["body"])
        bookmark = self.get("/api/record", id=key, **old)
        self.assertEqual(bookmark["path"], read["path"])
        self.assertEqual(bookmark["raw"].splitlines()[bookmark["resolvedLine"] - 1], sentence)
        with TemporaryDirectory() as profile:
            html = self.browser_html("record?" + urlencode({"path": archive["path"]}), profile)
            self.assertIn("Зимняя проба 1.", html)
            self.assertIn('href="#record/' + key + '"', html)
            self.assertNotIn("Редактировать</a>", html)
            archived = self.browser_html("record/" + key + "?" + urlencode(old), profile)
            self.assertIn('class="source-line highlight" aria-current="true"><span class="line-number">' + str(bookmark["resolvedLine"]) +
                          '</span><code class="line-text">' + sentence, archived)
            self.assertNotIn("Карточка изменилась после открытия обзора", archived)
            kept = "- 2020-01-06 — Зимняя проба 6."
            project.write_text(project.read_text().replace(kept, "- 2020-01-06 — Исправление."))
            stale = dict(old, line=initial.index(kept) + 1)
            html = self.browser_html("record/" + key + "?" + urlencode(stale), profile)
            self.assertIn("Карточка изменилась после открытия обзора", html)
            self.assertNotIn('class="source-line highlight"', html)
        (self.root / archive["path"]).write_text(read["raw"] + "Внешняя правка.\n")
        self.get("/api/record", path=archive["path"], expected=409)

    def test_folder_counts_cover_reports_templates_series_and_plan_groups(self):
        cards = [("Reports/2026/Выпуск.md", "report_issue", "issue"), ("Reports/Неделя.md", "weekly_review", "week"),
                 ("Settings/Templates/Reports/example/v1.md", "report_template", "example"),
                 ("Settings/Templates/Reports/example/v2.md", "report_template", "example"),
                 ("Settings/Formats/ReportSeries/Серия.md", "report_series", "series"),
                 ("Plans/Groups/calendar/Направление.md", "gantt_group", "group")]
        for name, kind, identifier in cards:
            path = self.root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(f'---\ntype: {kind}\nid: {identifier}\nschema_version: 1\ntitle: Карточка\n---\nМатериал.\n')
        (self.root / "Reports/Черновик.md").write_text("# Обычный Markdown")
        (self.root / "Plans/Копия.md").write_bytes((self.root / cards[0][0]).read_bytes())
        rows = self.get("/api/workspace")["folders"]
        counts = {r["path"]: r["count"] for r in rows}
        for folder, expected in (("Reports", 2), ("Reports/2026", 1), ("Settings", 3),
                                 ("Settings/Templates/Reports", 2), ("Settings/Formats/ReportSeries", 1),
                                 ("Plans", 1), ("Plans/Groups", 1)):
            self.assertEqual(counts[folder], expected, folder)
        offset = next(n for n, row in enumerate(rows) if row["path"] == "Reports")
        self.assertEqual(self.cli("--folders", "--offset", str(offset), "--limit", "1")["items"], [rows[offset]])

    def test_catalog_pages_and_scoped_states_refresh_from_live_markdown(self):
        areas = [storage.read_record(storage.create(self.root, "direction", name))["id"]
                 for name in ("ИТ-проекты", "Личное", "Парфюмерия")]
        project = storage.create(self.root, "project", "Разбор заявок", direction=areas[0])
        card = storage.read_record(project)
        summary = "Правила разбора согласованы."
        event = "Владелец утвердил правила разбора."
        updated = project_updates.write_update(self.root, card["id"], actor="manual", field="brief",
                                                text=summary, revision=card["revision"])
        project_updates.write_update(self.root, card["id"], actor="manual", field="event",
                                     text=event, date="2026-11-19", revision=updated["revision"])

        seen = []
        for offset in range(3):
            page = self.get("/api/direction-states", limit=1, offset=offset)
            self.assertEqual(self.cli("--states", "--limit", "1", "--offset", str(offset)), page)
            self.assertEqual((len(page["items"]), page["total"], page["truncated"]), (1, 3, offset < 2))
            seen.append(page["items"][0]["id"])
        self.assertCountEqual(seen, areas)

        def scoped():
            response = self.get("/api/direction-states", direction=areas[0])
            self.assertEqual(self.cli("--states", "--direction", areas[0]), response)
            item, = response["items"]
            return item

        area = scoped()
        self.assertEqual((area["id"], area["projectCount"], area["taskCount"]), (areas[0], 1, 0))
        self.assertIn(summary, [brief["text"] for brief in area["briefs"]])
        self.assertEqual((area["latest"]["text"], area["latest"]["date"]), (event, "2026-11-19"))
        for entry in (*area["briefs"], area["latest"]):
            source = entry["source"]
            self.assertEqual(entry["record"]["id"], card["id"])
            self.assertTrue(source["href"])
            detail = self.get("/api/record", id=entry["record"]["id"])
            self.assertEqual(detail["path"], source["path"])
            self.assertIn(entry["text"], detail["raw"].splitlines()[source["line"] - 1])
        revised = "Владелец опубликовал правила разбора."
        project.write_text(project.read_text(encoding="utf-8").replace(summary, revised), encoding="utf-8")
        area = scoped()
        self.assertIn(revised, [brief["text"] for brief in area["briefs"]])
        self.assertEqual(area["latest"]["text"], event)
        empty, = self.get("/api/direction-states", direction=areas[2])["items"]
        self.assertEqual((empty["briefs"], empty["latest"]), ([], None))
        self.assertEqual(self.get("/api/record", id=card["id"])["projectUpdates"]["brief"]["text"], revised)

    def test_task_event_opens_its_cited_line_and_detects_an_external_correction(self):
        area = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]
        task = Planning(self.root).create_task("Подготовить документы", direction=area)
        text = "Документы переданы."
        Gantt(self.root).edit({"id": task["id"], "revision": task["revision"], "actor": "manual",
                              "field": "latest", "date": "2026-11-20", "text": text})
        state, = self.get("/api/direction-states", direction=area)["items"]
        self.assertEqual((state["taskCount"], state["latest"]["text"]), (1, text))
        url = state["latest"]["source"]["href"].split("#", 1)[0]
        document = self.get(url)
        self.assertIn('id="cited-line"', document)
        self.assertIn(text, document)
        path = self.root / task["path"]
        revised = "Документы проверены."
        path.write_text(path.read_text(encoding="utf-8").replace(text, revised), encoding="utf-8")
        self.get(url, expected=409)
        item, = self.cli("--states", "--direction", area)["items"]
        self.assertEqual(item["latest"]["text"], revised)
