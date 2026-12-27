from datetime import date
import http.client
import json
from pathlib import Path
from urllib.parse import urlencode
import tempfile
import threading
import unittest

from examples.gantt_vault import generate
from second_brain.core import storage
from second_brain.gateway.api import vault_key
from second_brain.planning.api import Gantt, GanttFeedback, Planning
from second_brain.interfaces.web.webserver import server

if __package__:
    from .cli_test_helpers import run_cli
else:
    from cli_test_helpers import run_cli


class GanttInterfaces(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = generate(Path(temp.name) / "Учебные планы")
        self.planning = Planning(self.root)
        self.plan = next(p for p in self.planning.plans() if p["title"] == "План недели")
        self.httpd = server(self.root, 0, mode="work")
        worker = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.httpd.shutdown)

    def request(self, path, data=None, *, extra=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            conn.request("GET" if data is None else "POST", path,
                         body=json.dumps(data) if data is not None else None,
                         headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.httpd.server_port}",
                                  "X-Brain-Vault": self.httpd.vault_binding, **(extra or {})})
            reply = conn.getresponse()
            raw = reply.read()
            value = json.loads(raw) if "application/json" in reply.getheader("Content-Type") else raw.decode()
            return reply.status, value, dict(reply.getheaders())
        finally:
            conn.close()

    def cli(self, *args, data=None, success=True):
        payload = json.dumps(data) if data is not None else None
        result = run_cli(self.root, *args, stdin=payload)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return json.loads(result.stdout) if success else result.stderr

    def test_snapshot_and_dependency_links_follow_their_rows_after_manual_edits(self):
        from second_brain.planning.api import Cycles, Dependencies
        plan_id = self.plan["id"]
        a, b = self.planning.view(plan_id)["items"][:2]
        links = Dependencies(self.root)
        links.link(b["id"], a["id"])
        cycles = Cycles(self.root)
        cycles.close(plan_id, cycles.preview(plan_id)["revision"])
        for kind, owner, member in (("snapshot", self.plan, a), ("dependency", b, a)):
            with self.subTest(kind=kind):
                query = urlencode({"id": owner["id"], "kind": kind, "member": member["id"]})
                location = "/api/plan/row-source?" + query
                href = "/source/" + owner["id"] + "?" + query
                status, old, _ = self.request(location)
                self.assertEqual(status, 200)
                path = self.root / old["path"]
                lines = path.read_text().splitlines(keepends=True)
                # Move the whole managed section without changing one of its rows.
                marker = "## Итог цикла" if kind == "snapshot" else "## Предшественники"
                index = next(i for i, text in enumerate(lines) if text.startswith(marker))
                lines.insert(index, "Проверка владельца.\n")
                path.write_text("".join(lines))
                moved = path.rename(path.with_name("Перенесена " + path.name))
                status, resolved, _ = self.request(location)
                self.assertEqual((status, resolved), (200, {"path": moved.relative_to(self.root).as_posix(),
                                                            "start": old["start"] + 1}))
                status, page, _ = self.request(href)
                self.assertEqual(status, 200)
                self.assertIn('id="cited-line"><span class="line-number">' + str(resolved["start"]), page)
                self.assertIn(member["title"], page)
                if kind == "dependency":
                    links.link(b["id"], a["id"], remove=True)
                    self.assertEqual(self.request(href)[0], 404)
                else:
                    lines = moved.read_text().splitlines(keepends=True)
                    lines.pop(resolved["start"] - 1)
                    moved.write_text("".join(lines))
                    self.assertEqual(self.request(href)[0], 409)

    def test_three_directions_browser_to_cli_and_back(self):
        status, plan, _ = self.request("/api/plan?id=" + self.plan["id"])
        self.assertEqual(status, 200)
        self.assertTrue(any(t.get("due") is None for t in plan["items"]))
        for title in ("Проверить восстановление базы", "Забрать дорожный набор", "Сравнить кедровые пробы"):
            with self.subTest(title=title):
                row = next(t for t in plan["items"] if t["title"] == title)
                key = row["id"]
                status, card, _ = self.request("/api/plan/task?id=" + key)
                self.assertEqual(status, 200)
                original = card["latest"][0]
                source = original["sources"][0]
                self.assertIn(source["quote"], self.request(source["href"].split("#")[0])[1])
                edit = {"id": key, "revision": card["revision"], "field": "latest",
                        "entryId": original["id"], "text": title + ". Уточнение владельца."}
                self.assertEqual(self.request("/api/plan/task/edit", edit)[0], 200)
                self.assertEqual(self.request("/api/plan/task/edit", edit)[0], 409)
                seen = self.cli("gantt-row", key, "--manual")
                self.assertEqual(seen["latest"][0]["text"], edit["text"])
                self.assertTrue(seen["latest"][0]["manual"])
                self.cli("gantt-edit", data={**edit, "revision": seen["revision"], "sources": [source]}, success=False)
                self.cli("gantt-edit", data={"id": key, "revision": seen["revision"], "field": "brief",
                                            "text": source["quote"], "sources": [source]})
                reread = self.request("/api/plan/task?id=" + key)[1]
                self.assertEqual(reread["brief"]["text"], source["quote"])
                self.assertEqual(reread["latest"][0]["text"], edit["text"])
                self.assertEqual(reread["brief"]["author"], "ai")
                self.assertIn(edit["text"], (self.root / row["path"]).read_text())
                if title == "Проверить восстановление базы":
                    accepted = {**edit, "revision": reread["revision"], "text": source["quote"], "sources": [source]}
                    self.cli("gantt-edit", "--accept-manual", reread["revision"], data=accepted)
                    event = self.request("/api/plan/task?id=" + key)[1]["latest"][0]
                    self.assertEqual((event["author"], event["acceptedByOwner"], event["manual"]), ("ai", True, True))

                preview = self.request("/api/plan/due/preview", {"id": key, "due": "2026-12-01"})[1]
                self.assertEqual(len(preview["plans"]), 2)
                saved = self.request("/api/plan/due/apply", {"id": key, "due": preview["after"],
                                                           "revision": preview["revision"]})
                self.assertEqual(saved[0], 200)
                for parent in preview["plans"]:
                    items = self.request("/api/plan?id=" + parent["id"])[1]["items"]
                    self.assertEqual(next(t for t in items if t["id"] == key)["due"], "2026-12-01")

    def test_due_change_and_typo_correction_use_the_same_web_and_cli_preview(self):
        task = next(t for t in self.planning.tasks() if t["title"] == "Проверить восстановление базы")
        for correction, day in ((False, "2026-12-01"), (True, "2026-12-02")):
            reason = "Опечатка в протоколе" if correction else "Перенос окна проверки"
            body = {"id": task["id"], "due": day, "reason": reason, "correction": correction}
            command = ["task-due", task["id"], "--date", day, "--reason", reason]
            if correction:
                command.append("--correction")
            preview = self.request("/api/plan/due/preview", body)[1]
            self.assertEqual(preview["revision"], self.cli(*command)["revision"])
            apply = {**body, "revision": preview["revision"]}
            self.assertEqual(self.request("/api/plan/due/apply", {**apply, "reason": ""})[0], 409)
            if correction:
                saved = self.cli(*command, "--apply", preview["revision"])
            else:
                saved = self.request("/api/plan/due/apply", apply)[1]
            self.assertEqual(saved["change"]["reason"], reason)
            self.assertEqual(saved["change"].get("correction", False), correction)

    def test_start_edit_preserves_structured_markdown_properties(self):
        task = self.planning.create_task("Импортированная работа")
        path = self.root / task["path"]
        initial = path.read_text()
        for field in ("start: {date: 2026-11-20, source: meeting}", "start: [meeting, release]",
                      "start:\n- meeting\n- release"):
            with self.subTest(field=field):
                path.write_text(initial.replace("---\n", "---\n" + field + "\n", 1))
                before = path.read_bytes()
                status, card, _ = self.request("/api/plan/task?id=" + task["id"])
                self.assertEqual(status, 200)
                for value in ("2026-11-25", None):
                    status, error, _ = self.request("/api/plan/task/edit", {
                        "id": task["id"], "revision": card["revision"], "field": "start", "value": value})
                    self.assertEqual(status, 400)
                    self.assertIn("Markdown", error["error"])
                    self.assertEqual(path.read_bytes(), before)

    def test_owner_readiness_in_project_and_plan_survives_conflicts_and_closure(self):
        project = storage.read_record(storage.create(self.root, "project", "Обновление стенда"))["id"]
        task = self.planning.create_task("Подготовить стенд", project=project)
        period = self.planning.create_plan("Первый квартал")
        self.planning.add_task(period["id"], task["id"])
        endpoint = "/api/plan/okr/readiness"
        payload = {"id":task["id"], "revision":task["revision"], "value":"0", "date":"2026-11-28",
                   "kind":"estimate", "reason":"Договорились начать после поставки."}
        self.assertEqual(self.request(endpoint, {**payload, "planId":self.plan["id"]})[0], 409)
        status, saved, _ = self.request(endpoint, {**payload, "projectId":project})
        self.assertEqual(status, 200, saved)
        decision = saved["readiness"]
        self.assertEqual((decision["value"], decision["actor"], decision["origin"]), ("0", "manual", "gantt"))
        self.assertEqual(self.request(endpoint, {**payload, "projectId":project})[1]["revision"], saved["revision"])
        update = {**payload, "value":"73.5", "planId":period["id"]}
        self.assertEqual(self.request(endpoint, update)[0], 409)
        status, changed, _ = self.request(endpoint, {**update, "revision":saved["revision"]})
        self.assertEqual(status, 200, changed)
        self.assertEqual(self.cli("task-readiness", task["id"], "--limit", "1")["readiness"]["value"], "73.5")
        self.assertIsNone(self.planning.task(task["id"])["completed"])
        changes = self.request(endpoint + "?id=" + task["id"])[1]["items"]
        self.assertEqual([item["value"] for item in changes], ["73.5", "0"])
        pending = next(row for row in GanttFeedback(self.root).pending(period["id"]) if row["id"] == task["id"])
        self.assertEqual(pending["manualEntries"], 2)
        preview = self.request("/api/plan/close/preview", {"id":period["id"]})[1]
        self.assertEqual(self.request("/api/plan/close/apply", {"id":period["id"], "revision":preview["revision"]})[0], 200)
        self.assertEqual(self.request(endpoint, {**update, "value":"100", "revision":changed["revision"]})[0], 409)
        row = self.request("/api/plan?id=" + period["id"])[1]["items"][0]
        self.assertEqual(row["readiness"]["value"], "73.5")

    def test_review_reappears_after_native_edit_and_survives_ai_only_edits(self):
        feedback = GanttFeedback(self.root)
        for row in list(feedback.pending()):
            feedback.acknowledge(row["id"], row["token"])
        task = next(t for t in self.planning.tasks() if t["title"] == "Проверить восстановление базы")
        key = task["id"]
        card = Gantt(self.root).detail(key)
        file = self.root / task["path"]
        file.write_text(file.read_text().replace("\n" + card["brief"]["text"] + "\n", "\nСверил владелец.\n", 1))
        queue = self.cli("gantt-feedback", "--plan", self.plan["id"])
        self.assertEqual(queue["total"], 1)
        token = queue["items"][0]["token"]
        file.write_text(file.read_text().replace("Сверил владелец.", "Уточнил владелец.", 1))
        self.cli("gantt-reviewed", key, token, success=False)
        row, = self.cli("gantt-feedback")["items"]
        self.assertEqual((row["manualEntries"], row["firstReview"]), (1, False))
        self.assertTrue(self.cli("gantt-reviewed", key, row["token"])["changed"])
        self.assertFalse(self.cli("gantt-reviewed", key, row["token"])["changed"])
        card = Gantt(self.root).detail(key)
        event = card["latest"][0]
        self.cli("gantt-edit", data={"id": key, "revision": card["revision"], "field": "latest",
                                    "entryId": event["id"], "text": "Копия подготовлена.",
                                    "sources": event["sources"]})
        self.assertEqual(self.cli("gantt-feedback")["items"], [])

    def test_vault_binding_frame_protection_and_mutation_guards(self):
        identity = self.request("/api/planning-vault")[1]
        token = vault_key(self.root)
        self.assertEqual(identity["binding"], token)
        self.assertNotIn("workspaceEmbed", identity)
        self.assertEqual(self.request("/")[2].get("X-Frame-Options"), "DENY")
        self.assertEqual(self.request("/?embed=workspace&binding=" + token)[2].get("X-Frame-Options"), "DENY")
        self.assertEqual(self.request("/api/plan/task/edit", {}, extra={"X-Brain-Vault": "other"})[0], 409)
        self.assertEqual(self.request("/api/plans", extra={"Origin": "https://example.org"})[0], 403)
        self.assertEqual(self.request("/api/plan/task/edit", {"actor": "ai"})[0], 400)
        self.assertEqual(self.request("/api/plan/due/preview", {})[0], 400)
        task = next(t for t in self.planning.tasks() if t.get("start"))
        self.assertEqual(self.request("/api/plan/due/preview", {"id": task["id"], "due": "2026-11-01"})[0], 400)
        self.assertEqual(self.request("/api/plan/due/preview", {"id": task["id"], "due": None})[0], 200)

    def test_pages_always_deny_framing_and_inbox_enforces_vault_binding(self):
        identity = self.request("/api/planning-vault")[1]
        binding = identity["binding"]
        task = next(t for t in self.planning.tasks() if t["title"] == "Проверить восстановление базы")
        href = Gantt(self.root).detail(task["id"])["latest"][0]["sources"][0]["href"].split("#")[0]
        for page, expected in (("/", 200), ("/about.html", 200), (href, 200), ("/source/missing", 404),
                               ("/evidence/missing/missing", 404)):
            with self.subTest(page=page):
                status, html, headers = self.request(page)
                self.assertEqual(status, expected)
                self.assertEqual(headers.get("X-Frame-Options"), "DENY")
                policy = headers["Content-Security-Policy"]
                for directive in ("frame-ancestors 'none'", "script-src 'self'", "object-src 'none'", "base-uri 'none'"):
                    self.assertIn(directive, policy)
                self.assertNotIn("unsafe-inline", policy)
                if isinstance(html, str):
                    self.assertNotIn("/obsidian-workspace.js", html)
        content = {"title": "Работа", "text": "Из браузера"}
        self.assertEqual(self.request("/api/inbox/text", content, extra={"X-Brain-Vault": "wrong"})[0], 409)
        self.assertEqual(self.request("/api/inbox/text", content, extra={"X-Brain-Vault": binding})[0], 201)

    def test_work_created_in_project_is_live_without_a_period(self):
        project_path = storage.create(self.root, "project", "Длинный проект", due="2027-12-31")
        project = storage.read_record(project_path)["id"]
        scope = "/api/plan/project-gantt?id=" + project
        self.assertEqual(self.request(scope)[1]["items"], [])
        self.assertIn(project, [p["id"] for p in self.request("/api/plan/activity")[1]["projects"]])
        plans_before = self.planning.plans()
        rows = []
        for kind in ("task", "milestone"):
            payload = {"title": "Работа " + kind, "kind": kind, "projectId": project, "requestId": "year-" + kind}
            code, row, _ = self.request("/api/plan/project-work", payload)
            self.assertEqual(code, 200, row)
            self.assertEqual(self.request("/api/plan/project-work", payload)[1]["id"], row["id"])
            rows.append(row["id"])
        self.assertEqual({r["id"] for r in self.request(scope)[1]["items"]}, set(rows))
        self.assertEqual(self.planning.plans(), plans_before)
        update = {"projectId": project, "id": rows[0], "due": "2027-11-01"}
        preview = self.request("/api/plan/due/preview", update)[1]
        self.assertEqual(preview["plans"], [])
        self.assertEqual(self.request("/api/plan/due/apply", {**update, "revision": preview["revision"]})[0], 200)
        self.assertEqual(self.planning.task(rows[0])["due"], update["due"])
        outside = self.planning.create_task("Другая работа")
        self.assertEqual(self.request("/api/plan/due/preview", {**update, "id": outside["id"]})[0], 409)
        project_path.unlink()
        self.assertEqual(self.request("/api/plan/due/preview", update)[0], 409)
        self.assertEqual(self.request(scope)[0], 404)

    def test_project_membership_feedback_survives_closure_and_stale_acknowledgement(self):
        plan = self.planning.create_plan("Годовой портфель")
        pid = plan["id"]
        project = storage.read_record(storage.create(self.root, "project", "Переезд"))["id"]
        chosen = self.planning.create_task("Выбрать одно помещение", project=project)
        self.planning.create_task("Принять ремонт", project=project)
        endpoint = "/api/plan/project-membership"
        write = {"id":pid, "projectId":project, "present":True, "revision":plan["revision"]}
        self.assertEqual(self.request(endpoint, {**write, "actor":"ai"})[0], 400)
        self.assertEqual(self.request(endpoint, {**write, "present":"true"})[0], 400)
        status, included, _ = self.request(endpoint, write)
        self.assertEqual(status, 200, included)
        self.assertEqual(self.planning.view(pid)["items"], [])
        link = self.cli("activity-list", "--view", "projects", "--plan", pid)["items"][0]["planLink"]
        self.assertEqual((link["explicitlyIncluded"], link["taskCount"]), (True, 0))
        task = {"id":pid, "projectId":project, "taskId":chosen["id"], "revision":included["revision"]}
        status, added, _ = self.request("/api/plan/project-task", task)
        self.assertEqual(status, 200, added)
        self.assertEqual(self.request("/api/plan/project-task", {**task, "revision":added["revision"]})[1]["changed"], False)
        self.assertEqual([r["id"] for r in self.planning.view(pid)["items"]], [chosen["id"]])
        self.assertEqual(self.request(endpoint, {**write, "present":False})[0], 409)
        pending = self.cli("plan-project", pid, "--history", "--pending", "--limit", "1")
        self.assertTrue(pending["truncated"])
        event, = pending["items"]
        from second_brain.core import state_store
        self.assertEqual((event["action"], event["actor"], event["taskId"]), ("add-task", "manual", chosen["id"]))
        self.assertEqual(event["path"], state_store.relative_path(self.root, "plan", pid))
        self.assertEqual(event["line"], 0)
        self.assertIn("Выбрать одно помещение", (self.root / event["path"]).read_text())
        self.assertNotIn("<!-- brain-project-change:", (self.root / plan["path"]).read_text())
        history = self.request("/api/plan/project-history?id=" + pid + "&pending=1&offset=1")[1]
        self.assertEqual(history["items"][0]["action"], "include")
        self.assertEqual(history["token"], pending["token"])
        self.assertTrue(self.request(endpoint, {**write, "revision":added["revision"], "present":False})[1]["changed"])
        self.assertEqual(self.request("/api/plan/reviewed", {"id":pid, "token":pending["token"]})[0], 409)
        queue = self.request("/api/plan/feedback?planId=" + pid)[1]["items"]
        plan_row = next(row for row in queue if row["kind"] == "plan-projects")
        self.assertEqual(plan_row["manualEntries"], 3)
        self.assertNotEqual(plan_row["token"], pending["token"])
        ai = self.cli("plan-project", pid, "--include", project, "--revision", self.planning.view(pid)["revision"])
        self.assertTrue(ai["changed"])
        self.assertEqual(self.cli("plan-project", pid, "--history")["items"][0]["actor"], "ai")
        close = self.cli("plan-close", pid)
        self.cli("plan-close", pid, "--apply", close["revision"])
        row, = self.cli("gantt-feedback", "--plan", pid)["items"]
        self.assertEqual((row["token"], row["manualEntries"]), (plan_row["token"], 3))
        file = self.root / plan["path"]
        snapshot = file.read_bytes()
        self.assertTrue(self.cli("gantt-reviewed", pid, row["token"])["changed"])
        self.assertFalse(self.cli("gantt-reviewed", pid, row["token"])["changed"])
        self.assertEqual(self.cli("gantt-feedback", "--plan", pid)["items"], [])
        self.assertEqual(file.read_bytes(), snapshot)

    def test_only_new_web_decisions_reenter_the_plan_queue(self):
        plan = self.planning.create_plan("План инвентаризации")
        pid = plan["id"]
        project = storage.read_record(storage.create(self.root, "project", "Учёт"))["id"]
        task = self.planning.create_task("Сверить остаток", project=project)
        write = {"id":pid, "projectId":project, "present":True, "revision":plan["revision"]}
        rev = self.request("/api/plan/project-membership", write)[1]["revision"]
        token = self.cli("plan-project", pid, "--history", "--pending")["token"]
        self.assertTrue(self.request("/api/plan/reviewed", {"id":pid, "token":token})[1]["changed"])
        ai = self.cli("plan-project", pid, "--task", task["id"], "--project", project, "--revision", rev)
        self.assertEqual(self.cli("plan-project", pid, "--history", "--pending")["items"], [])
        self.request("/api/plan/project-membership", {**write, "revision":ai["revision"], "present":False})
        page = self.cli("plan-project", pid, "--history", "--pending")
        self.assertEqual([(e["action"], e["actor"]) for e in page["items"]], [("exclude", "manual")])
        self.assertNotEqual(token, page["token"])
        self.assertEqual(self.request("/api/plan/reviewed", {"id":pid, "token":token})[0], 409)
        self.assertEqual(self.planning.view(pid)["items"][0]["id"], task["id"])

    def test_older_events_page_matches_visible_card_and_revision(self):
        task = next(t for t in self.planning.tasks() if t["title"] == "Проверить восстановление базы")
        gantt = Gantt(self.root)
        revision = task["revision"]
        for n in range(13):
            row = gantt.edit({"id": task["id"], "revision": revision, "actor": "manual",
                              "field": "latest", "text": f"Запись {n}", "date": f"2026-10-{n+1:02}"})
            revision = row["revision"]
        url = "/api/plan/events?id=" + task["id"]
        first = self.request(url)[1]
        second = self.request(url + "&offset=12")[1]
        self.assertEqual(first["items"], self.request("/api/plan/task?id=" + task["id"])[1]["latest"])
        self.assertTrue(first["truncated"])
        self.assertEqual(second["revision"], revision)
        self.assertEqual([e["text"] for e in second["items"]], ["Запись 1", "Запись 0"])
        self.assertEqual((second["total"], second["truncated"]), (14, False))

    def test_agreement_forecast_and_completion_from_http_and_markdown(self):
        def field_values(row):
            return row["due"], row["forecast"], row["completed"]
        day = min(date(2026, 11, 22), date.today()).isoformat()
        tasks = {t["title"]: t for t in self.planning.tasks()}
        feedback = GanttFeedback(self.root)
        for row in list(feedback.pending()):
            feedback.acknowledge(row["id"], row["token"])
        for title, predicted in (("Проверить восстановление базы", "2026-11-27"),
                                 ("Забрать дорожный набор", "2026-11-28"),
                                 ("Сравнить кедровые пробы", "2026-11-26")):
            with self.subTest(title=title):
                task = tasks[title]
                key = task["id"]
                parents = self.planning.plans_for_task(key)
                self.assertEqual(len(parents), 2)
                plan_files = {self.root / p["path"]: (self.root / p["path"]).read_bytes() for p in parents}
                url = "/api/plan/schedule/"
                edit = {"id": key, "field": "forecast", "value": predicted, "reason": "Новая оценка владельца"}
                status, preview, _ = self.request(url + "preview", edit)
                self.assertEqual(status, 200)
                self.assertEqual((preview["before"], preview["after"]), (task["forecast"], predicted))
                self.assertEqual(field_values(self.planning.task(key)), field_values(task))
                self.assertEqual(self.request(url + "apply", {**edit, "revision": preview["revision"]})[0], 200)
                self.assertEqual(self.request(url + "preview", {"id": key, "field": "completed", "value": day})[0], 400)
                # A separately confirmed result can also precede the planned start.
                fact = {"id": key, "field": "completed", "value": day, "reason": "Владелец сверил результат и дату"}
                checked = self.request(url + "preview", fact)[1]
                saved = self.request(url + "apply", {**fact, "revision": checked["revision"]})
                self.assertEqual(saved[0], 200)
                for p in parents:
                    rows = self.request("/api/plan?id=" + p["id"])[1]["items"]
                    self.assertEqual(field_values(next(r for r in rows if r["id"] == key)),
                                     (task["due"], predicted, fact["value"]))
                self.assertEqual(field_values(self.cli("gantt-row", key)), (task["due"], predicted, fact["value"]))
                detail = self.request("/api/plan/task?id=" + key)[1]
                self.assertEqual([c["field"] for c in detail["scheduleHistory"][:2]], ["completed", "forecast"])
                self.assertEqual(detail["scheduleHistory"][0]["actor"], "manual")
                for file, original in plan_files.items():
                    self.assertEqual(file.read_bytes(), original)

                change = next(r for r in feedback.pending() if r["id"] == key)
                self.assertEqual(field_values(change), field_values(detail))
                feedback.acknowledge(key, change["token"])
                file = self.root / task["path"]
                file.write_text(file.read_text().replace('forecast: "' + predicted + '"', 'forecast: "2026-12-04"', 1))
                native = next(r for r in feedback.pending() if r["id"] == key)
                self.assertEqual(native["forecast"], "2026-12-04")
                self.assertNotEqual(native["token"], change["token"])

    def group_fixture(self):
        from second_brain.okr.api import KeyResults
        service = KeyResults(self.root)
        area = storage.read_record(storage.create(self.root, "direction", "Учебная сверка"))["id"]
        plan = self.planning.create_plan("Сверка результатов")["id"]
        goal = service.create_objective("Провести сверку", plan_id=plan, direction=area)
        kr = service.create("Обе пробы сверены", objective_id=goal["id"])
        observation = "2026-11-26. Обе пробы проверены, параметры согласованы."
        proof = storage.create(self.root, "note", "Протокол сверки", observation)
        source = {"path": proof.relative_to(self.root.resolve()).as_posix(), "line": storage.read_record(proof)["body_start"],
                  "quote": observation}
        return service, plan, goal, kr, source

    def test_owner_outcome_overrides_ai_classification_across_http_and_cli(self):
        _, plan, goal, kr, source = self.group_fixture()
        key = "result/" + kr["id"]
        rows = self.cli("gantt-outcomes", plan)
        self.assertEqual([r["ownerKey"] for r in rows["items"]], ["objective/" + goal["id"], key])
        self.assertTrue(all(r["outcome"] is None for r in rows["items"]))
        command = ("gantt-outcome", plan, key, "--mode", "deadline", "--reason", "Ожидаем акт сверки")
        self.cli(*command, "--revision", rows["revision"], "--due-quarter", "2027-Q1", success=False)
        classified = self.cli(*command, "--revision", rows["revision"])
        self.assertEqual(classified["outcome"]["actor"], "ai")
        url = "/api/plan/outcome"
        manual = {"id": plan, "ownerKey": key, "revision": classified["revision"],
                  "mode": "deadline", "dueQuarter": "2027-Q1", "confirmedOnTime": True}
        self.assertEqual(self.request(url, {**manual, "revision": rows["revision"]})[0], 409)
        self.assertEqual(self.request(url, {**manual, "actor": "ai"})[0], 400)
        status, saved, _ = self.request(url, manual)
        self.assertEqual(status, 200, saved)
        self.assertTrue(saved["changed"])
        self.assertEqual(saved["outcome"]["actor"], "manual")
        self.assertIsNone(saved["outcome"]["completed"])
        self.assertIsNone(saved["outcome"]["due"])
        self.assertTrue(saved["outcome"]["confirmedOnTime"])
        self.assertEqual(saved["outcome"]["dueQuarter"], "2027-Q1")
        self.cli(*command, "--revision", saved["revision"], "--source", source["path"],
                 "--line", str(source["line"]), "--quote", source["quote"], success=False)
        view = self.request("/api/plan?id=" + plan)[1]
        self.assertEqual(view["objectives"][0]["results"][0]["outcome"], saved["outcome"])
        reread = self.cli("gantt-outcomes", plan, "--owner-key", key, "--full")
        self.assertEqual(reread["revision"], saved["revision"])
        self.assertEqual(reread["items"][0]["outcome"], saved["outcome"])
        self.assertEqual(len(saved["outcome"]["history"]), 2)

    def test_summary_row_http_owner_and_cli_approval_have_the_same_revision(self):
        _, plan, goal, kr, source = self.group_fixture()
        address = {"kind": "objective", "id": goal["id"], "planId": plan}
        url = "/api/plan/row?" + urlencode(address)
        status, initial, _ = self.request(url)
        self.assertEqual(status, 200)
        post = {**address, "field": "brief", "revision": initial["revision"], "text": "Ручная формулировка"}
        self.assertEqual(self.request("/api/plan/row/edit", {**post, "actor": "ai"})[0], 400)
        status, saved, _ = self.request("/api/plan/row/edit", post)
        self.assertEqual(status, 200)
        self.assertEqual(self.request("/api/plan/row/edit", post)[0], 409)
        args = ("gantt-row", goal["id"], "--plan", plan, "--kind", "objective")
        manual = self.cli(*args, "--manual")
        self.assertEqual(manual["revision"], saved["revision"])
        self.assertEqual(manual["brief"]["text"], "Ручная формулировка")
        edit = {**post, "text": "Сверка завершена. • Сделано: проверены обе пробы.",
                "sources": [source], "revision": saved["revision"]}
        self.assertIn("защищено", self.cli("gantt-edit", data=edit, success=False))
        self.cli("gantt-edit", "--accept-manual", initial["revision"], data=edit, success=False)
        self.assertEqual(self.request(url)[1]["revision"], saved["revision"])
        result = self.cli("gantt-edit", "--accept-manual", saved["revision"], data=edit)
        reread = self.request(url)[1]
        self.assertEqual(reread["revision"], result["revision"])
        summary = reread["brief"]
        self.assertEqual((summary["text"], summary["author"], summary["manual"], summary["acceptedByOwner"]),
                         (edit["text"], "ai", True, True))
        citation, = summary["sources"]
        self.assertIn(source["quote"], self.request(citation["href"].split("#")[0])[1])
        change = self.cli(*args, "--changes", "--limit", "1")["items"][0]
        self.assertEqual((change["before"], change["after"], change["actor"]), (post["text"], edit["text"], "ai"))
        self.assertEqual(self.cli("gantt-row", kr["id"], "--plan", plan, "--kind", "key_result")["brief"]["text"], "")
        self.assertEqual(self.request("/api/plan/row?" + urlencode({**address, "planId": self.plan["id"]}))[0], 404)

    def test_cli_group_validation_boundaries_and_event_proof(self):
        _, plan, _, kr, source = self.group_fixture()
        identity = {"id": kr["id"], "kind": "key_result", "planId": plan}
        args = ("gantt-row", kr["id"], "--plan", plan, "--kind", "key_result")
        original = self.cli(*args)
        valid = "А" * 160 + " • Сделано: " + "б" * 240 + " • Дальше: " + "в" * 240 + " • Срок: "
        valid += "г" * (700 - len(valid))
        edit = {**identity, "revision": original["revision"], "field": "brief", "text": valid, "sources": [source]}
        for invalid, reason in [
            ("", "2400"),
            ("   ", "2400"),
            (valid + "д", "700"),
            ("Итог <!-- plan-members -->", "служебные метки"),
        ]:
            with self.subTest(reason=reason, sample=invalid[:25]):
                self.assertIn(reason, self.cli("gantt-edit", data={**edit, "text": invalid}, success=False))
        for refs in ([], [{**source, "quote": "Отсутствующая цитата"}]):
            self.cli("gantt-edit", data={**edit, "sources": refs}, success=False)
        self.assertEqual(self.cli(*args)["revision"], original["revision"])
        freeform = self.cli("gantt-edit", data={**edit, "text": "Итог без раздела • Вероятность: высокая"})
        self.assertEqual(self.cli(*args)["brief"]["text"], "Итог без раздела • Вероятность: высокая")
        accepted = self.cli("gantt-edit", data={**edit, "revision": freeform["revision"]})
        self.assertEqual(self.cli(*args)["brief"]["text"], valid)
        event = {**edit, "revision": accepted["revision"], "field": "latest", "text": "Записан результат сверки."}
        for payload in (event, {**event, "date": "2026-11-27"}, {**event, "date": "2026-11-26", "sources": []}):
            self.cli("gantt-edit", data=payload, success=False)
        dated = self.cli("gantt-edit", data={**event, "date": "2026-11-26"})
        self.cli("gantt-edit", data={**event, "revision": dated["revision"], "date": None, "text": "Запись без даты события."})
        url = "/api/plan/row/events?" + urlencode(identity)
        first = self.request(url + "&limit=1")[1]
        second = self.request(url + "&limit=1&offset=1")[1]
        self.assertEqual(first["latestTotal"], 2)
        self.assertEqual(first["latest"][0]["date"], "2026-11-26")
        self.assertIsNone(second["latest"][0]["date"])
        self.assertEqual(self.cli(*args, "--limit", "1", "--offset", "1")["latest"], second["latest"])

    def test_child_events_are_attributed_scoped_and_separate_in_http_and_cli(self):
        from second_brain.planning.api import set_parent
        service, plan, goal, kr, source = self.group_fixture()
        tasks = [self.planning.create_task(title) for title in ("Сверить серию", "Проверить пробу", "Вне цели")]
        parent, child, outside = tasks
        for task in tasks:
            state = self.planning.add_task(plan, task["id"])
        set_parent(self.planning, plan, child["id"], parent["id"], state["revision"])
        service.link(kr["id"], parent["id"], kr["revision"])
        for task in tasks:
            self.cli("gantt-edit", data={"id": task["id"], "revision": task["revision"], "field": "latest",
                                         "date": "2026-11-26", "sources": [source], "text": task["title"] + " — готово."})
        task_detail = Gantt(self.root).detail(parent["id"])
        technical = {"id": parent["id"], "revision": task_detail["revision"], "field": "latest",
                     "entryKind": "maintenance", "date": "2026-11-26",
                     "text": "влияние пересчитано · обновлена таблица", "sources": [source]}
        self.cli("gantt-edit", data=technical)
        self.assertEqual(Gantt(self.root).detail(parent["id"])["latestTotal"], 2)
        address = {"kind": "objective", "id": goal["id"], "planId": plan}
        url = "/api/plan/row?" + urlencode(address)
        before = self.request(url)[1]
        own = {**address, "revision": before["revision"], "field": "latest", "text": "Решение по цели"}
        self.assertEqual(self.request("/api/plan/row/edit", own)[0], 200)
        work = self.request("/api/plan/row/work-events?" + urlencode(address))[1]
        self.assertEqual(work["total"], 2)
        self.assertEqual({(item["taskId"], item["taskPath"], item["taskTitle"]) for item in work["items"]},
                         {(task["id"], task["path"], task["title"]) for task in (parent, child)})
        for item in work["items"]:
            self.assertEqual((item["text"], item["sources"][0]["quote"]), (item["taskTitle"] + " — готово.", source["quote"]))
        subset = self.cli("gantt-row", kr["id"], "--kind", "key_result", "--plan", plan, "--work-events", "--limit", "1", "--offset", "1")
        self.assertEqual(subset["items"], work["items"][1:])
        unrelated = self.cli("gantt-row", "outside", "--kind", "group", "--plan", plan, "--work-events")["items"]
        self.assertEqual([item["taskId"] for item in unrelated], [outside["id"]])
        self.assertEqual([item["text"] for item in self.request(url)[1]["latest"]], [own["text"]])

    def test_initiative_work_is_plan_local_atomic_and_separate_from_the_manual_brief(self):
        service, plan, goal, kr, source = self.group_fixture()
        parent = self.planning.create_task("Сверить серию", direction=goal["direction"])
        service.link(kr["id"], parent["id"], kr["revision"])
        saved = Gantt(self.root).edit({
            "id": parent["id"], "revision": parent["revision"], "actor": "manual",
            "field": "brief", "text": "Ручной итог владельца.",
        })
        endpoint = "/api/plan/initiative-work"
        address = {"id": plan, "parentId": parent["id"], "revision": self.planning.view(plan)["revision"]}
        create = {**address, "title": "Проверить пробу", "due": "2026-11-28", "requestId": "trial"}
        status, child, _ = self.request(endpoint, create)
        self.assertEqual(status, 200, child)
        self.assertEqual((child["direction"], child["due"]), (goal["direction"], "2026-11-28"))
        self.assertEqual(self.request(endpoint, create)[1]["id"], child["id"])
        self.assertEqual(self.request(endpoint, {**create, "requestId": "stale"})[0], 409)
        self.assertEqual(len([r for r in self.planning.tasks() if r["title"] == create["title"]]), 1)
        other = self.planning.create_task("Проверить журнал")
        link = {**address, "revision": self.planning.view(plan)["revision"], "taskId": other["id"]}
        self.assertEqual(self.request(endpoint, link)[0], 200)
        self.assertEqual(self.request(endpoint, link)[0], 200)
        current = self.planning.view(plan)
        self.assertEqual({row["id"] for row in current["items"] if row.get("parentId") == parent["id"]},
                         {child["id"], other["id"]})
        self.assertEqual([r["id"] for r in service.show(kr["id"])["tasks"]], [parent["id"]])
        self.assertEqual(self.request(endpoint, {**link, "parentId": child["id"], "revision": current["revision"]})[0], 400)
        self.cli("gantt-edit", data={"id": child["id"], "revision": child["revision"], "field": "latest",
                                     "date": "2026-11-26", "sources": [source], "text": "Проба проверена."})
        events = self.cli("gantt-row", parent["id"], "--plan", plan, "--work-events")
        query = urlencode({"id": parent["id"], "planId": plan, "kind": "initiative"})
        self.assertEqual(self.request("/api/plan/row/work-events?" + query)[1]["items"], events["items"])
        self.assertEqual(events["items"][0]["taskId"], child["id"])
        self.assertEqual(events["items"][0]["sources"][0]["quote"], source["quote"])
        self.assertEqual(Gantt(self.root).detail(parent["id"])["revision"], saved["revision"])
